"""Rung 7: Real APScheduler 4 `AsyncScheduler` running & completing jobs on `pgdorm`."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from apscheduler import AsyncScheduler, Job, JobOutcome, JobResult

from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.apscheduler.datastore import PgdormDataStore, PgdormEventBroker
from tests.test_support.ladder import error_text, record, schema_pool

pytestmark = [
    pytest.mark.cases,
    pytest.mark.integration,
    pytest.mark.pool_mode("direct"),  # PgdormEventBroker uses session-level LISTEN/NOTIFY
]

CASE = Path(__file__).parent


async def _double_value(x: int) -> int:
    return x * 2


async def test_7_their_code(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Run real `AsyncScheduler` with `PgdormDataStore` + `PgdormEventBroker` (1-RTT release)."""
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, pg_db.schema) as pool:
            store = PgdormDataStore(pool)
            broker = PgdormEventBroker(pool, channel=f"aps_{pg_db.schema}")

            async with AsyncScheduler(data_store=store, event_broker=broker) as scheduler:
                await scheduler.start_in_background()
                result_val = await scheduler.run_job(_double_value, args=[21])
                assert result_val == 42

            # Direct 1-RTT proof of `release_job` pipeline (insert result + delete job + decr task).
            now = datetime.now(UTC)
            probe_job = Job(
                id=uuid4(),
                task_id=f"{_double_value.__module__}:{_double_value.__qualname__}",
                executor="async",
                created_at=now,
                result_expiration_time=timedelta(minutes=5),
            )
            await store.add_job(probe_job)
            probe_res = JobResult(
                job_id=probe_job.id,
                outcome=JobOutcome.success,
                started_at=now,
                finished_at=now,
                expires_at=now + timedelta(minutes=5),
                return_value=14,
            )
            # Use LocalEventBroker during trace so we measure DataStore's release_job RTT alone.
            from apscheduler.eventbrokers.local import LocalEventBroker

            store._event_broker = LocalEventBroker()
            async with pool.trace() as tr:
                await store.release_job("probe-sched", probe_job, probe_res)
            release_rtts = tr.rtts
            assert release_rtts == 1

            outcome = {
                "status": "pass",
                "tasks_run": ["AsyncScheduler.run_job(_double_value, [21]) -> 42"],
                "release_job_rtts": release_rtts,
                "datastore_methods_called": sorted(set(store.calls)),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, pg_db.schema)}
    record(CASE / "__captured__" / "ladder", "7_their_code", outcome, request)
