"""APScheduler 4 adoption ladder (audit, bind, fresh build, assimilate with enums, ops)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from apscheduler import Job, JobOutcome, JobResult, Task
from apscheduler.eventbrokers.local import LocalEventBroker

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.apscheduler.datastore import PgdormDataStore
from tests.test_support.ladder import (
    apply_sql,
    drop_schema,
    error_text,
    prepare_schema,
    record,
    residual,
    run_audit,
    run_bind,
    run_fresh_build,
    schema_pool,
)

CASE_DIR = Path(__file__).parent
UPSTREAM_SQL = (CASE_DIR / "upstream" / "schema.sql").read_text(encoding="utf-8")
CAPTURED_DIR = CASE_DIR / "__captured__" / "ladder"

pytestmark = [pytest.mark.cases, pytest.mark.integration]


def _setup(pg_db: TestDB, pg_info: PgContainerInfo, schema: str) -> None:
    prepare_schema(pg_db, pg_info, schema)
    apply_sql(pg_db, pg_info, schema, UPSTREAM_SQL)


async def test_1_audit(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_aps_audit"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "1_audit", await run_audit(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_2_bind(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_aps_bind"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "2_bind", await run_bind(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_3_fresh_build(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    src = f"{pg_db.schema}_aps_src"
    dst = f"{pg_db.schema}_aps_dst"
    _setup(pg_db, pg_info, src)
    prepare_schema(pg_db, pg_info, dst)
    try:
        outcome = await run_fresh_build(pg_info, src, dst)
        record(CAPTURED_DIR, "3_fresh_build", outcome, request)
    finally:
        drop_schema(pg_db, pg_info, dst)
        drop_schema(pg_db, pg_info, src)


async def test_5_assimilate(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Assimilate APScheduler's upstream schema (including PG enums -> TypeTables)."""
    schema = f"{pg_db.schema}_aps_assimilate"
    _setup(pg_db, pg_info, schema)
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, schema) as pool:
            live = await pgm.introspect_schema(pool, schema)
            adoption = pgm.suggest_adoption_map(live, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
            scaffold = await pgm.scaffold_from_db(
                pool, schema=schema, adoption=adoption, mode=pgm.enums.ScaffoldMode.ASSIMILATE
            )
            ns: dict[str, object] = {}
            exec(compile(scaffold.code, "<assimilate scaffold>", "exec"), ns)
            app = ns["APP"]
            assert isinstance(app, pgm.MigrationApp)

            adoption_plan = await pgm.plan_adoption(
                pool, app.tables, adoption=adoption, schema=schema, online=False
            )
            assert len(adoption_plan.impact_warnings) == 0
            for step in adoption_plan.plan.steps:
                await pgm.execute_step(pool, step)

            left = await residual(pool, schema, app)
            assert left == 0
            outcome = {
                "status": "pass",
                "planned_ops": len(adoption_plan.plan.ops),
                "impact_warnings": len(adoption_plan.impact_warnings),
                "residual_ops": left,
                "detail": (
                    f"{len(adoption_plan.plan.ops)} assimilation ops applied cleanly, "
                    "0 blockers, 0 residual ops"
                ),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, schema)}
    finally:
        drop_schema(pg_db, pg_info, schema)
    record(CAPTURED_DIR, "5_assimilate", outcome, request)


async def test_6_ports(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Verify core DataStore operations: add_task, add_job, acquire_jobs, release_job, result."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        store = PgdormDataStore(pool)
        store._event_broker = LocalEventBroker()
        await store.setup()

        task = Task(id="demo:add", func="demo:add", job_executor="async")
        await store.add_task(task)
        assert (await store.get_task("demo:add")).id == "demo:add"

        now = datetime.now(UTC)
        job = Job(
            id=uuid4(),
            task_id="demo:add",
            executor="async",
            created_at=now,
            result_expiration_time=timedelta(minutes=5),
        )
        await store.add_job(job)

        acquired = await store.acquire_jobs("sched-1", timedelta(seconds=30), limit=5)
        assert [j.id for j in acquired] == [job.id]

        # Second worker sees zero jobs thanks to SKIP LOCKED / active lease.
        assert await store.acquire_jobs("sched-2", timedelta(seconds=30), limit=5) == []

        res = JobResult(
            job_id=job.id,
            outcome=JobOutcome.success,
            started_at=now,
            finished_at=now,
            expires_at=now + timedelta(minutes=5),
            return_value=5,
        )
        await store.release_job("sched-1", job, res)
        fetched = await store.get_job_result(job.id)
        assert fetched is not None
        assert fetched.return_value == 5

        record(
            CAPTURED_DIR,
            "6_ports",
            {
                "status": "pass",
                "ported": ["add_task", "add_job", "acquire_jobs", "release_job", "get_job_result"],
                "not_ported": {},
            },
            request,
        )
