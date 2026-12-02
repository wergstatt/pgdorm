"""APScheduler 4 DataStore + EventBroker conformance contract against live PG 18."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from apscheduler import (
    ConflictingIdError,
    ConflictPolicy,
    Job,
    JobOutcome,
    JobResult,
    Schedule,
    Task,
)
from apscheduler.eventbrokers.local import LocalEventBroker
from apscheduler.triggers.interval import IntervalTrigger

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.apscheduler.datastore import PgdormDataStore
from tests.test_support.ladder import schema_pool

pytestmark = [pytest.mark.cases, pytest.mark.integration]


async def test_apscheduler_conformance_schedules_conflict_and_1rtt_release(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    """Verify schedule conflict policies, SKIP LOCKED leases, and 1-RTT release_job pipeline."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        store = PgdormDataStore(pool)
        store._event_broker = LocalEventBroker()
        await store.setup()

        task = Task(id="conformance:echo", func="conformance:echo", job_executor="async")
        await store.add_task(task)

        now = datetime.now(UTC)
        sched = Schedule(
            id="sched-1",
            task_id="conformance:echo",
            trigger=IntervalTrigger(seconds=10),
            next_fire_time=now - timedelta(seconds=1),
            job_executor="async",
        )
        await store.add_schedule(sched, ConflictPolicy.exception)
        with pytest.raises(ConflictingIdError):
            await store.add_schedule(sched, ConflictPolicy.exception)

        acquired_scheds = await store.acquire_schedules("worker-a", timedelta(seconds=30), 5)
        assert [s.id for s in acquired_scheds] == ["sched-1"]
        assert await store.acquire_schedules("worker-b", timedelta(seconds=30), 5) == []

        job = Job(
            id=uuid4(),
            task_id="conformance:echo",
            executor="async",
            created_at=now,
            result_expiration_time=timedelta(minutes=5),
        )
        await store.add_job(job)
        leased = await store.acquire_jobs("worker-a", timedelta(seconds=30), limit=1)
        assert len(leased) == 1

        res = JobResult(
            job_id=job.id,
            outcome=JobOutcome.success,
            started_at=now,
            finished_at=now,
            expires_at=now + timedelta(minutes=5),
            return_value="hello",
        )
        # Hero Moment: release_job executes INSERT result + DELETE job + UPDATE task in 1 RTT!
        async with pool.trace() as tr:
            await store.release_job("worker-a", job, res)
        assert tr.rtts == 1
        assert await store.get_jobs() == []
        stored = await store.get_job_result(job.id)
        assert stored is not None
        assert stored.return_value == "hello"
