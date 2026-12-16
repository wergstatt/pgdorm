"""Live PostgreSQL 18 integration tests for quickstart and library-author doc snippets."""

# --- doc:quickstart_app ---
import asyncio
import os

import pgdorm as pg


class Guest(pg.Table, schema="public"):
    guest_id: pg.Col[int] = pg.pk()
    email: pg.Col[str] = pg.col(unique=True)
    first_name: pg.Col[str]
    last_name: pg.Col[str]
    full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)


SCHEMA = pg.Registry(Guest)


async def main() -> None:
    async with await pg.Pool.connect(os.environ["DATABASE_URL"]) as pool:
        await pool.create_all(SCHEMA)
        jumbo = await pool.one(
            pg.insert(Guest)
            .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
            .returning(Guest)
        )
        found = await pool.one(pg.select(Guest).where(Guest.guest_id == jumbo.guest_id))
        print(f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>")


if __name__ == "__main__":
    asyncio.run(main())
# --- /doc:quickstart_app ---

from collections.abc import AsyncIterator, Iterator  # noqa: E402 — standalone doc snippet precedes test imports
from uuid import uuid4  # noqa: E402 — standalone doc snippet precedes test imports

import pytest  # noqa: E402 — standalone doc snippet precedes test imports

from pgdorm import typing as pgt  # noqa: E402 — standalone doc snippet precedes test imports
from pgdorm.migrate import MigrationApp, check_drift, sync_schema  # noqa: E402 — standalone doc snippet precedes test imports
from pgdorm.testing import PG18_IMAGE, TestDB, make_db_fixtures, postgres_container  # noqa: E402 — standalone doc snippet precedes test imports
from pgdorm.typing import ReadPool, Transaction  # noqa: E402 — standalone doc snippet precedes test imports

pytestmark = pytest.mark.integration


def _register_quickstart_conftest(namespace: dict[str, object]) -> None:
    # --- doc:conftest_three_liner ---
    # tests/conftest.py — xdist-safe pg_dsn, pg_template, and per-test db fixtures in 3 lines
    namespace.update(make_db_fixtures(SCHEMA))
    # --- /doc:conftest_three_liner ---


async def test_first_shift_quickstart(pg_db: TestDB) -> None:
    pool: pg.Pool = pg_db
    await pool.create_all(SCHEMA)
    fixtures: dict[str, object] = {}
    _register_quickstart_conftest(fixtures)
    assert set(fixtures) == {"pg_dsn", "pg_template", "db"}
    jumbo = await pool.one(
        pg.insert(Guest)
        .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
        .returning(Guest)
    )
    found = await pool.one(pg.select(Guest).where(Guest.guest_id == jumbo.guest_id))
    assert (
        f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>"
        == f"Checked in #{jumbo.guest_id}: Jumbo Kalahari <jumbo@dorm.example>"
    )


# ---------------------------------------------------------------------------
# docs/guide/library-authors.md — Isolated Registry, Protocols, Migrations, Testing
# ---------------------------------------------------------------------------


# --- doc:lib_registry ---
class Job(pg.Table, schema="public"):
    job_id: pg.Col[int] = pg.pk()
    queue: pg.Col[str] = pg.col(index=True)
    payload: pg.Col[str] = pg.col()


class JobAttempt(pg.Table, schema="public"):
    job_attempt_id: pg.Col[int] = pg.pk()
    job_id: pg.Col[int] = pg.fk(Job.job_id, on_delete=pg.enums.OnDelete.NO_ACTION)


def build_registry() -> pgt.FrozenRegistry:
    reg = pg.Registry()
    reg.register(Job, JobAttempt)
    return reg.freeze()


LIB_REGISTRY: pgt.FrozenRegistry = build_registry()
# --- /doc:lib_registry ---


# --- doc:lib_protocols ---
async def get_job(conn: ReadPool | Transaction, job_id: int) -> Job | None:
    return await conn.one_or_none(pg.select(Job).where(Job.job_id == job_id))


async def enqueue_job(tx: Transaction, queue: str, payload: str) -> Job:
    return await tx.one(pg.insert(Job).values(Job(queue=queue, payload=payload)).returning(Job))


# --- /doc:lib_protocols ---


# --- doc:lib_migrations ---
APP = MigrationApp(
    schemas=("my_lib", "public"),
    tables=LIB_REGISTRY.tables,
    schema="my_lib",
)


async def setup_library(pool: pg.Pool, schema: str = "my_lib") -> None:
    await sync_schema(pool, tables=LIB_REGISTRY.tables, title="init_library", schema=schema)


async def ensure_no_drift(pool: pg.Pool, schema: str = "my_lib") -> None:
    report = await check_drift(pool, tables=LIB_REGISTRY.tables, schema=schema)
    if not report.in_sync:
        raise RuntimeError(f"my_lib schema drift detected: {report}")


# --- /doc:lib_migrations ---


# --- doc:lib_idempotent ---
async def claim_idempotent(pool: pg.Pool, job_id: int) -> bool:
    try:
        await pool.execute(
            pg.insert(Job).values(Job(job_id=job_id, queue="default", payload=f"job:{job_id}"))
        )
    except pg.UniqueViolationError:
        return False
    return True


# --- /doc:lib_idempotent ---


# --- doc:lib_conftest ---
@pytest.fixture(scope="session")
def example_pg_dsn() -> Iterator[str]:
    with postgres_container(image=PG18_IMAGE) as pg_container:
        yield pg_container.get_connection_url()


@pytest.fixture
async def example_db(example_pg_dsn: str) -> AsyncIterator[TestDB]:
    schema = f"t_{uuid4().hex[:12]}"
    async with await pg.Pool.connect(example_pg_dsn) as admin:
        await admin.create_schema(schema)
    try:
        async with await pg.Pool.connect(example_pg_dsn, search_path=schema) as pool:
            test_db = TestDB(pool, schema=schema)
            await test_db.create_all(*LIB_REGISTRY.tables)
            yield test_db
    finally:
        async with await pg.Pool.connect(example_pg_dsn) as admin:
            await admin.drop_schema(schema, cascade=True)


# --- /doc:lib_conftest ---


async def test_library_authors_end_to_end(pg_db: TestDB) -> None:
    pool: pg.Pool = pg_db
    await setup_library(pool, schema=pg_db.schema)
    await ensure_no_drift(pool, schema=pg_db.schema)

    async with pool.transaction() as tx:
        created = await enqueue_job(tx, "emails", "jumbo@dorm.example")
        inside_tx = await get_job(tx, created.job_id)
        assert inside_tx is not None
        assert inside_tx.queue == "emails"

    fetched = await get_job(pool, created.job_id)
    assert fetched is not None
    assert fetched.job_id == created.job_id

    assert await claim_idempotent(pool, 9001) is True
    assert await claim_idempotent(pool, 9001) is False
