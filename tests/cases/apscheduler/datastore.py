"""Drop-in APScheduler 4 `DataStore` + `EventBroker` on assimilated `pgdorm` tables."""

import asyncio
from collections.abc import Iterable, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from typing import Any
from uuid import UUID

from apscheduler import (
    CoalescePolicy,
    ConflictingIdError,
    ConflictPolicy,
    Event,
    Job,
    JobAdded,
    JobOutcome,
    JobReleased,
    JobResult,
    Schedule,
    ScheduleAdded,
    ScheduleRemoved,
    ScheduleResult,
    ScheduleUpdated,
    Task,
    TaskAdded,
    TaskLookupError,
    TaskRemoved,
    TaskUpdated,
)
from apscheduler.abc import EventBroker, Serializer
from apscheduler.datastores.base import BaseExternalDataStore
from apscheduler.eventbrokers.base import BaseExternalEventBroker
from apscheduler.serializers.pickle import PickleSerializer

import pgdorm as pg


class JobOutcomeKind(IntEnum):
    SUCCESS = 1
    ERROR = 2
    MISSED_START_DEADLINE = 3
    DESERIALIZATION_FAILED = 4
    CANCELLED = 5
    ABANDONED = 6


class CoalescePolicyKind(IntEnum):
    EARLIEST = 1
    LATEST = 2
    ALL = 3


_OUTCOME_TO_KIND = {
    JobOutcome.success: JobOutcomeKind.SUCCESS,
    JobOutcome.error: JobOutcomeKind.ERROR,
    JobOutcome.missed_start_deadline: JobOutcomeKind.MISSED_START_DEADLINE,
    JobOutcome.deserialization_failed: JobOutcomeKind.DESERIALIZATION_FAILED,
    JobOutcome.cancelled: JobOutcomeKind.CANCELLED,
    JobOutcome.abandoned: JobOutcomeKind.ABANDONED,
}
_KIND_TO_OUTCOME = {v: k for k, v in _OUTCOME_TO_KIND.items()}
_COALESCE_TO_KIND = {
    CoalescePolicy.earliest: CoalescePolicyKind.EARLIEST,
    CoalescePolicy.latest: CoalescePolicyKind.LATEST,
    CoalescePolicy.all: CoalescePolicyKind.ALL,
}
_KIND_TO_COALESCE = {v: k for k, v in _COALESCE_TO_KIND.items()}


class JobOutcomeType(pg.TypeTable, enum=JobOutcomeKind):
    job_outcome_type_id: pg.Col[JobOutcomeKind] = pg.pk()
    code: pg.Col[str] = pg.col(unique=True)


class CoalescePolicyType(pg.TypeTable, enum=CoalescePolicyKind):
    coalesce_policy_type_id: pg.Col[CoalescePolicyKind] = pg.pk()
    code: pg.Col[str] = pg.col(unique=True)


class ApsTask(pg.Table):
    aps_task_id: pg.Col[int] = pg.pk(default=pg.identity())
    task_id: pg.Col[str] = pg.col(unique=True)
    func: pg.Col[str | None] = pg.col(default=None)
    job_executor: pg.Col[str]
    max_running_jobs: pg.Col[int | None] = pg.col(default=None)
    misfire_grace_time: pg.Col[timedelta | None] = pg.col(default=None)
    metadata: pg.Col[pg.Jsonb[dict[str, Any]]]
    running_jobs: pg.Col[int] = pg.col(default=0)


class ApsSchedule(pg.Table):
    aps_schedule_id: pg.Col[int] = pg.pk(default=pg.identity())
    schedule_id: pg.Col[str] = pg.col(unique=True)
    task_id: pg.Col[str]
    trigger: pg.Col[bytes | None] = pg.col(default=None)
    args: pg.Col[bytes | None] = pg.col(default=None)
    kwargs: pg.Col[bytes | None] = pg.col(default=None)
    paused: pg.Col[bool] = pg.col(default=False)
    coalesce_policy_type_id: pg.Col[CoalescePolicyKind] = pg.fk(
        CoalescePolicyType.coalesce_policy_type_id
    )
    misfire_grace_time: pg.Col[timedelta | None] = pg.col(default=None)
    max_jitter: pg.Col[timedelta | None] = pg.col(default=None)
    job_executor: pg.Col[str]
    job_result_expiration_time: pg.Col[timedelta | None] = pg.col(default=None)
    metadata: pg.Col[pg.Jsonb[dict[str, Any]]]
    last_fire_time: pg.Col[datetime | None] = pg.col(default=None)
    next_fire_time: pg.Col[datetime | None] = pg.col(default=None)
    acquired_by: pg.Col[str | None] = pg.col(default=None)
    acquired_until: pg.Col[datetime | None] = pg.col(default=None)


class ApsJob(pg.Table):
    aps_job_id: pg.Col[int] = pg.pk(default=pg.identity())
    job_id: pg.Col[UUID] = pg.col(unique=True)
    task_id: pg.Col[str]
    args: pg.Col[bytes]
    kwargs: pg.Col[bytes]
    schedule_id: pg.Col[str | None] = pg.col(default=None)
    scheduled_fire_time: pg.Col[datetime | None] = pg.col(default=None)
    executor: pg.Col[str]
    jitter: pg.Col[timedelta | None] = pg.col(default=None)
    start_deadline: pg.Col[datetime | None] = pg.col(default=None)
    result_expiration_time: pg.Col[timedelta | None] = pg.col(default=None)
    metadata: pg.Col[pg.Jsonb[dict[str, Any]]]
    created_at: pg.Col[datetime]
    acquired_by: pg.Col[str | None] = pg.col(default=None)
    acquired_until: pg.Col[datetime | None] = pg.col(default=None)


class ApsJobResult(pg.Table):
    aps_job_result_id: pg.Col[int] = pg.pk(default=pg.identity())
    job_id: pg.Col[UUID] = pg.col(unique=True)
    job_outcome_type_id: pg.Col[JobOutcomeKind] = pg.fk(JobOutcomeType.job_outcome_type_id)
    started_at: pg.Col[datetime | None] = pg.col(default=None)
    finished_at: pg.Col[datetime]
    expires_at: pg.Col[datetime]
    exception: pg.Col[bytes | None] = pg.col(default=None)
    return_value: pg.Col[bytes | None] = pg.col(default=None)


ALL_TABLES = (
    JobOutcomeType,
    CoalescePolicyType,
    ApsTask,
    ApsSchedule,
    ApsJob,
    ApsJobResult,
)


class PgdormEventBroker(BaseExternalEventBroker):
    """Native PostgreSQL `LISTEN`/`NOTIFY` EventBroker powered by `pgdorm.Pool`."""

    def __init__(self, pool: pg.Pool, channel: str = "apscheduler_events") -> None:
        super().__init__()
        self._pool = pool
        self._channel = channel
        self._listener_task: asyncio.Task[None] | None = None

    async def start(self, exit_stack: AsyncExitStack, logger: Any) -> None:
        await super().start(exit_stack, logger)
        listener = await exit_stack.enter_async_context(self._pool.listen(self._channel))

        async def _pump() -> None:
            async for notif in listener:
                event = self.reconstitute_event(notif.payload.encode("latin1"))
                if event is not None:
                    await self.publish_local(event)

        self._listener_task = asyncio.create_task(_pump())
        exit_stack.callback(self._listener_task.cancel)

    async def publish(self, event: Event) -> None:
        payload = self.generate_notification(event).decode("latin1")
        await self._pool.notify(self._channel, payload)


class PgdormDataStore(BaseExternalDataStore):
    """APScheduler 4 `DataStore` with 1-RTT pipelined `release_job` and `SKIP LOCKED` leases."""

    def __init__(self, pool: pg.Pool, serializer: Serializer | None = None) -> None:
        super().__init__(serializer=serializer or PickleSerializer())
        self._pool = pool
        self.calls: list[str] = []

    async def setup(self) -> None:
        await self._pool.create_all(*ALL_TABLES)
        await self._pool.execute(
            pg.insert_many(
                JobOutcomeType,
                [
                    JobOutcomeType(job_outcome_type_id=k, code=o.name)
                    for o, k in _OUTCOME_TO_KIND.items()
                ],
            ).on_conflict_do_nothing()
        )
        await self._pool.execute(
            pg.insert_many(
                CoalescePolicyType,
                [
                    CoalescePolicyType(coalesce_policy_type_id=k, code=p.name)
                    for p, k in _COALESCE_TO_KIND.items()
                ],
            ).on_conflict_do_nothing()
        )

    async def start(
        self, exit_stack: AsyncExitStack, event_broker: EventBroker, logger: Any
    ) -> None:
        await super().start(exit_stack, event_broker, logger)
        await self.setup()

    async def add_task(self, task: Task) -> None:
        self.calls.append("add_task")
        existing = await self._pool.one_or_none(
            pg.select(ApsTask).where(ApsTask.task_id == task.id)
        )
        row = ApsTask(
            task_id=task.id,
            func=task.func,
            job_executor=task.job_executor,
            max_running_jobs=task.max_running_jobs,
            misfire_grace_time=task.misfire_grace_time,
            metadata=dict(task.metadata),
            running_jobs=existing.running_jobs if existing else 0,
        )
        await self._pool.execute(
            pg.insert(ApsTask)
            .values(row)
            .on_conflict_do_update(
                ApsTask.task_id,
                func=pg.excluded(ApsTask.func),
                job_executor=pg.excluded(ApsTask.job_executor),
                max_running_jobs=pg.excluded(ApsTask.max_running_jobs),
                misfire_grace_time=pg.excluded(ApsTask.misfire_grace_time),
                metadata=pg.excluded(ApsTask.metadata),
            )
        )
        event = TaskUpdated(task_id=task.id) if existing else TaskAdded(task_id=task.id)
        await self._event_broker.publish(event)

    async def remove_task(self, task_id: str) -> None:
        await self._pool.execute(pg.delete(ApsTask).where(ApsTask.task_id == task_id))
        await self._event_broker.publish(TaskRemoved(task_id=task_id))

    def _row_to_task(self, r: ApsTask) -> Task:
        kw: dict[str, Any] = {
            "id": r.task_id,
            "func": r.func,
            "job_executor": r.job_executor,
            "max_running_jobs": r.max_running_jobs,
            "misfire_grace_time": r.misfire_grace_time,
            "metadata": dict(r.metadata),
        }
        return Task(**kw)

    async def get_task(self, task_id: str) -> Task:
        row = await self._pool.one_or_none(pg.select(ApsTask).where(ApsTask.task_id == task_id))
        if row is None:
            raise TaskLookupError(task_id)
        return self._row_to_task(row)

    async def get_tasks(self) -> list[Task]:
        rows = await self._pool.all(pg.select(ApsTask).order_by(ApsTask.task_id.asc()))
        return [self._row_to_task(r) for r in rows]

    async def get_schedules(self, ids: set[str] | None = None) -> list[Schedule]:
        stmt = pg.select(ApsSchedule).order_by(ApsSchedule.schedule_id.asc())
        if ids is not None:
            stmt = stmt.where(ApsSchedule.schedule_id.in_any(list(ids)))
        rows = await self._pool.all(stmt)
        return [self._row_to_schedule(r) for r in rows]

    async def add_schedule(self, schedule: Schedule, conflict_policy: ConflictPolicy) -> None:
        self.calls.append("add_schedule")
        row = ApsSchedule(
            schedule_id=schedule.id,
            task_id=schedule.task_id,
            trigger=self.serializer.serialize(schedule.trigger),
            args=self.serializer.serialize(schedule.args),
            kwargs=self.serializer.serialize(schedule.kwargs),
            paused=schedule.paused,
            coalesce_policy_type_id=_COALESCE_TO_KIND[schedule.coalesce],
            misfire_grace_time=schedule.misfire_grace_time,
            max_jitter=schedule.max_jitter,
            job_executor=schedule.job_executor,
            job_result_expiration_time=schedule.job_result_expiration_time,
            metadata=dict(schedule.metadata),
            last_fire_time=schedule.last_fire_time,
            next_fire_time=schedule.next_fire_time,
        )
        try:
            await self._pool.execute(pg.insert(ApsSchedule).values(row))
            await self._event_broker.publish(
                ScheduleAdded(
                    schedule_id=schedule.id,
                    task_id=schedule.task_id,
                    next_fire_time=schedule.next_fire_time,
                )
            )
        except pg.UniqueViolationError:
            if conflict_policy is ConflictPolicy.exception:
                err_cls: Any = ConflictingIdError
                raise err_cls(schedule.id) from None
            if conflict_policy is ConflictPolicy.replace:
                await self._pool.execute(
                    pg.insert(ApsSchedule)
                    .values(row)
                    .on_conflict_do_update(
                        ApsSchedule.schedule_id,
                        trigger=pg.excluded(ApsSchedule.trigger),
                        args=pg.excluded(ApsSchedule.args),
                        kwargs=pg.excluded(ApsSchedule.kwargs),
                        paused=pg.excluded(ApsSchedule.paused),
                        next_fire_time=pg.excluded(ApsSchedule.next_fire_time),
                    )
                )
                await self._event_broker.publish(
                    ScheduleUpdated(
                        schedule_id=schedule.id,
                        task_id=schedule.task_id,
                        next_fire_time=schedule.next_fire_time,
                    )
                )

    async def remove_schedules(self, ids: Iterable[str], *, finished: bool = False) -> None:
        id_list = list(ids)
        if not id_list:
            return
        await self._pool.execute(
            pg.delete(ApsSchedule).where(ApsSchedule.schedule_id.in_any(id_list))
        )
        for sid in id_list:
            await self._event_broker.publish(
                ScheduleRemoved(schedule_id=sid, task_id="", finished=finished)
            )

    async def acquire_schedules(
        self, scheduler_id: str, lease_duration: timedelta, limit: int
    ) -> list[Schedule]:
        now = datetime.now(UTC)
        until = now + lease_duration
        async with self._pool.transaction() as tx:
            rows = await tx.all(
                pg.select(ApsSchedule)
                .where(
                    (ApsSchedule.paused == False)  # noqa: E712
                    & (ApsSchedule.next_fire_time <= now)
                    & (ApsSchedule.acquired_until.is_null() | (ApsSchedule.acquired_until < now))
                )
                .order_by(ApsSchedule.next_fire_time.asc())
                .limit(limit)
                .for_update(skip_locked=True)
            )
            if rows:
                sids = [r.schedule_id for r in rows]
                await tx.execute(
                    pg.update(ApsSchedule)
                    .set(acquired_by=scheduler_id, acquired_until=until)
                    .where(ApsSchedule.schedule_id.in_any(sids))
                )
        return [self._row_to_schedule(r) for r in rows]

    async def release_schedules(self, scheduler_id: str, results: Sequence[ScheduleResult]) -> None:
        for res in results:
            await self._pool.execute(
                pg.update(ApsSchedule)
                .set(
                    last_fire_time=res.last_fire_time,
                    next_fire_time=res.next_fire_time,
                    acquired_by=None,
                    acquired_until=None,
                )
                .where(
                    (ApsSchedule.schedule_id == res.schedule_id)
                    & (ApsSchedule.acquired_by == scheduler_id)
                )
            )
            await self._event_broker.publish(
                ScheduleUpdated(
                    schedule_id=res.schedule_id,
                    task_id=res.task_id,
                    next_fire_time=res.next_fire_time,
                )
            )

    async def get_next_schedule_run_time(self) -> datetime | None:
        rows = await self._pool.all(
            pg.select(ApsSchedule)
            .where((ApsSchedule.paused == False) & ApsSchedule.next_fire_time.is_not_null())  # noqa: E712
            .order_by(ApsSchedule.next_fire_time.asc())
            .limit(1)
        )
        return rows[0].next_fire_time if rows else None

    async def add_job(self, job: Job) -> None:
        self.calls.append("add_job")
        row = ApsJob(
            job_id=job.id,
            task_id=job.task_id,
            args=self.serializer.serialize(job.args),
            kwargs=self.serializer.serialize(job.kwargs),
            schedule_id=job.schedule_id,
            scheduled_fire_time=job.scheduled_fire_time,
            executor=job.executor,
            jitter=job.jitter,
            start_deadline=job.start_deadline,
            result_expiration_time=job.result_expiration_time,
            metadata=dict(job.metadata),
            created_at=job.created_at,
        )
        await self._pool.execute(pg.insert(ApsJob).values(row))
        await self._event_broker.publish(
            JobAdded(job_id=job.id, task_id=job.task_id, schedule_id=job.schedule_id)
        )

    async def get_jobs(self, ids: Iterable[UUID] | None = None) -> list[Job]:
        stmt = pg.select(ApsJob).order_by(ApsJob.created_at.asc())
        if ids is not None:
            stmt = stmt.where(ApsJob.job_id.in_any(list(ids)))
        return [self._row_to_job(r) for r in await self._pool.all(stmt)]

    async def acquire_jobs(
        self, scheduler_id: str, lease_duration: timedelta, limit: int | None = None
    ) -> list[Job]:
        self.calls.append("acquire_jobs")
        now = datetime.now(UTC)
        until = now + lease_duration
        async with self._pool.transaction() as tx:
            stmt = (
                pg.select(ApsJob)
                .where(ApsJob.acquired_until.is_null() | (ApsJob.acquired_until < now))
                .order_by(ApsJob.created_at.asc())
                .for_update(skip_locked=True)
            )
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = await tx.all(stmt)
            if rows:
                jids = [r.job_id for r in rows]
                await tx.execute(
                    pg.update(ApsJob)
                    .set(acquired_by=scheduler_id, acquired_until=until)
                    .where(ApsJob.job_id.in_any(jids))
                )
        return [self._row_to_job(r) for r in rows]

    async def release_job(self, scheduler_id: str, job: Job, result: JobResult) -> None:
        """Hero Moment: insert JobResult + delete Job + decr running_jobs in 1 wire RTT."""
        self.calls.append("release_job")
        res_row = ApsJobResult(
            job_id=result.job_id,
            job_outcome_type_id=_OUTCOME_TO_KIND[result.outcome],
            started_at=result.started_at,
            finished_at=result.finished_at,
            expires_at=result.expires_at,
            exception=self.serializer.serialize(result.exception) if result.exception else None,
            return_value=(
                self.serializer.serialize(result.return_value)
                if result.return_value is not None
                else None
            ),
        )
        # --- doc:release_job_pipeline ---
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            if result.expires_at > result.finished_at:
                pipe.add(pg.insert(ApsJobResult).values(res_row).on_conflict_do_nothing())
            pipe.add(pg.delete(ApsJob).where(ApsJob.job_id == job.id))
            pipe.add(
                pg.update(ApsTask)
                .set(running_jobs=ApsTask.running_jobs - 1)
                .where((ApsTask.task_id == job.task_id) & (ApsTask.running_jobs > 0))
            )
        # --- /doc:release_job_pipeline ---
        released_kw: dict[str, Any] = {
            "job_id": job.id,
            "scheduler_id": scheduler_id,
            "task_id": job.task_id,
            "schedule_id": job.schedule_id,
            "scheduled_start": job.scheduled_fire_time,
            "started_at": result.started_at,
            "outcome": result.outcome,
        }
        await self._event_broker.publish(JobReleased(**released_kw))

    async def get_job_result(self, job_id: UUID) -> JobResult | None:
        row = await self._pool.one_or_none(
            pg.select(ApsJobResult).where(ApsJobResult.job_id == job_id)
        )
        if row is None:
            return None
        res_kw: dict[str, Any] = {
            "job_id": row.job_id,
            "outcome": _KIND_TO_OUTCOME[row.job_outcome_type_id],
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "expires_at": row.expires_at,
            "exception": self.serializer.deserialize(row.exception) if row.exception else None,
            "return_value": (
                self.serializer.deserialize(row.return_value)
                if row.return_value is not None
                else None
            ),
        }
        return JobResult(**res_kw)

    async def reap_abandoned_jobs(self, scheduler_id: str) -> None:
        await self._pool.execute(
            pg.update(ApsJob)
            .set(acquired_by=None, acquired_until=None)
            .where(ApsJob.acquired_by == scheduler_id)
        )

    async def cleanup(self) -> None:
        now = datetime.now(UTC)
        await self._pool.execute(pg.delete(ApsJobResult).where(ApsJobResult.expires_at <= now))

    def _row_to_schedule(self, r: ApsSchedule) -> Schedule:
        kw: dict[str, Any] = {
            "id": r.schedule_id,
            "task_id": r.task_id,
            "trigger": self.serializer.deserialize(r.trigger) if r.trigger else None,
            "args": self.serializer.deserialize(r.args) if r.args else (),
            "kwargs": self.serializer.deserialize(r.kwargs) if r.kwargs else {},
            "paused": r.paused,
            "coalesce": _KIND_TO_COALESCE[r.coalesce_policy_type_id],
            "misfire_grace_time": r.misfire_grace_time,
            "max_jitter": r.max_jitter,
            "job_executor": r.job_executor,
            "job_result_expiration_time": r.job_result_expiration_time,
            "metadata": dict(r.metadata),
            "last_fire_time": r.last_fire_time,
            "next_fire_time": r.next_fire_time,
            "acquired_by": r.acquired_by,
            "acquired_until": r.acquired_until,
        }
        return Schedule(**kw)

    def _row_to_job(self, r: ApsJob) -> Job:
        kw: dict[str, Any] = {
            "id": r.job_id,
            "task_id": r.task_id,
            "args": self.serializer.deserialize(r.args),
            "kwargs": self.serializer.deserialize(r.kwargs),
            "schedule_id": r.schedule_id,
            "scheduled_fire_time": r.scheduled_fire_time,
            "executor": r.executor,
            "jitter": r.jitter,
            "start_deadline": r.start_deadline,
            "result_expiration_time": r.result_expiration_time,
            "metadata": dict(r.metadata),
            "created_at": r.created_at,
            "acquired_by": r.acquired_by,
            "acquired_until": r.acquired_until,
        }
        return Job(**kw)
