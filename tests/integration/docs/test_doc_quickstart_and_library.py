"""Live PostgreSQL 18 integration tests for quickstart and library-author doc snippets."""

# --- doc:quickstart_app ---
import asyncio
import os

# --- /doc:quickstart_app ---
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Annotated
from uuid import uuid4

import httpx
import pytest

# --- doc:prod_fastapi_lifespan ---
from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# --- /doc:prod_fastapi_lifespan ---
# --- doc:quickstart_app ---
import pgdorm as pgd

# --- /doc:quickstart_app ---
from pgdorm import typing as pgt
from pgdorm.migrate import MigrationApp, check_drift, sync_schema
from pgdorm.testing import (
    PG18_IMAGE,
    TestDB,
    assert_sql_cov,
    make_db_fixtures,
    postgres_container,
    sql_coverage,
)
from pgdorm.typing import ReadPool, Transaction
from tests.test_support.dorm import ACT1_TABLES
from tests.test_support.dorm import Guest as DormGuest
from tests.test_support.dorm import GuestReview as DormGuestReview

pytestmark = pytest.mark.integration


# --- doc:quickstart_app ---
class Guest(pgd.Table, schema="public"):
    guest_id: pgd.Col[int] = pgd.pk()
    email: pgd.Col[str] = pgd.col(unique=True)
    first_name: pgd.Col[str]
    last_name: pgd.Col[str]
    full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)


SCHEMA = pgd.Registry(Guest)


async def main() -> None:
    async with await pgd.Pool.connect(os.environ["DATABASE_URL"]) as pool:
        await pool.create_all(SCHEMA)
        jumbo = await pool.one(
            pgd.insert(Guest)
            .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
            .returning(Guest)
        )
        found = await pool.one(pgd.select(Guest).where(Guest.guest_id == jumbo.guest_id))
        print(f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>")


if __name__ == "__main__":
    asyncio.run(main())
# --- /doc:quickstart_app ---


def _register_quickstart_conftest(namespace: dict[str, object]) -> None:
    # --- doc:conftest_three_liner ---
    # tests/conftest.py — xdist-safe pg_dsn, pg_template, and per-test db fixtures in 3 lines
    namespace.update(make_db_fixtures(SCHEMA))
    # --- /doc:conftest_three_liner ---


async def test_first_shift_quickstart(pg_db: TestDB) -> None:
    pool: pgd.Pool = pg_db
    await pool.create_all(SCHEMA)
    fixtures: dict[str, object] = {}
    _register_quickstart_conftest(fixtures)
    assert set(fixtures) == {"pg_dsn", "pg_template", "db"}
    jumbo = await pool.one(
        pgd.insert(Guest)
        .values(Guest(email="jumbo@dorm.example", first_name="Jumbo", last_name="Kalahari"))
        .returning(Guest)
    )
    found = await pool.one(pgd.select(Guest).where(Guest.guest_id == jumbo.guest_id))
    assert (
        f"Checked in #{found.guest_id}: {found.full_name} <{found.email}>"
        == f"Checked in #{jumbo.guest_id}: Jumbo Kalahari <jumbo@dorm.example>"
    )


# ---------------------------------------------------------------------------
# docs/guide/library-authors.md — Isolated Registry, Protocols, Migrations, Testing
# ---------------------------------------------------------------------------


# --- doc:lib_registry ---
class Job(pgd.Table, schema="public"):
    job_id: pgd.Col[int] = pgd.pk()
    queue: pgd.Col[str] = pgd.col(index=True)
    payload: pgd.Col[str] = pgd.col()


class JobAttempt(pgd.Table, schema="public"):
    job_attempt_id: pgd.Col[int] = pgd.pk()
    job_id: pgd.Col[int] = pgd.fk(Job.job_id, on_delete=pgd.enums.OnDelete.NO_ACTION)


def build_registry() -> pgt.FrozenRegistry:
    reg = pgd.Registry()
    reg.register(Job, JobAttempt)
    return reg.freeze()


LIB_REGISTRY: pgt.FrozenRegistry = build_registry()
# --- /doc:lib_registry ---


# --- doc:lib_protocols ---
async def get_job(conn: ReadPool | Transaction, job_id: int) -> Job | None:
    return await conn.one_or_none(pgd.select(Job).where(Job.job_id == job_id))


async def enqueue_job(tx: Transaction, queue: str, payload: str) -> Job:
    return await tx.one(pgd.insert(Job).values(Job(queue=queue, payload=payload)).returning(Job))


# --- /doc:lib_protocols ---


# --- doc:lib_migrations ---
APP = MigrationApp(
    schemas=("my_lib", "public"),
    tables=LIB_REGISTRY.tables,
    schema="my_lib",
)


async def setup_library(pool: pgd.Pool, schema: str = "my_lib") -> None:
    await sync_schema(pool, tables=LIB_REGISTRY.tables, title="init_library", schema=schema)


async def ensure_no_drift(pool: pgd.Pool, schema: str = "my_lib") -> None:
    report = await check_drift(pool, tables=LIB_REGISTRY.tables, schema=schema)
    if not report.in_sync:
        raise RuntimeError(f"my_lib schema drift detected: {report}")


# --- /doc:lib_migrations ---


# --- doc:lib_idempotent ---
async def claim_idempotent(pool: pgd.Pool, job_id: int) -> bool:
    try:
        await pool.execute(
            pgd.insert(Job).values(Job(job_id=job_id, queue="default", payload=f"job:{job_id}"))
        )
    except pgd.errors.UniqueViolationError:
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
    async with await pgd.Pool.connect(example_pg_dsn) as admin:
        await admin.create_schema(schema)
    try:
        async with await pgd.Pool.connect(example_pg_dsn, search_path=schema) as pool:
            test_db = TestDB(pool, schema=schema)
            await test_db.create_all(*LIB_REGISTRY.tables)
            yield test_db
    finally:
        async with await pgd.Pool.connect(example_pg_dsn) as admin:
            await admin.drop_schema(schema, cascade=True)


# --- /doc:lib_conftest ---


async def test_library_authors_end_to_end(pg_db: TestDB) -> None:
    assert pg_db.schema is not None
    pool: pgd.Pool = pg_db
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


# ---------------------------------------------------------------------------
# docs/guide/production-apps.md — Typed FastAPI Routes & DualPool Lifespan
# ---------------------------------------------------------------------------


# --- doc:prod_fastapi_lifespan ---
class HealthResponse(BaseModel):
    ok: bool
    open_conns: int
    prepared_hit_ratio: float


class GuestSummaryOut(BaseModel):
    guest_id: int
    email: str
    full_name: str


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    pool = await pgd.Pool.connect("postgresql://postgres:dorm@localhost:5432/postgres")
    app.state.pool = pool
    try:
        yield
    finally:
        pool.drain()
        await pool.close()


def get_pool(request: Request) -> pgd.Pool:
    pool: pgd.Pool = request.app.state.pool
    return pool


type PoolDep = Annotated[pgd.Pool, Depends(get_pool)]


def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)

    @app.exception_handler(pgd.errors.NoResultError)
    async def _not_found(_req: Request, _exc: pgd.errors.NoResultError) -> JSONResponse:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(pgd.errors.UniqueViolationError)
    async def _conflict(_req: Request, exc: pgd.errors.UniqueViolationError) -> JSONResponse:
        return JSONResponse({"detail": exc.constraint_name or "Already exists"}, status_code=409)

    @app.exception_handler(pgd.errors.OptimisticLockError)
    async def _stale(_req: Request, _exc: pgd.errors.OptimisticLockError) -> JSONResponse:
        return JSONResponse({"detail": "Concurrent edit conflict"}, status_code=409)

    @app.exception_handler(pgd.errors.RetryablePgError)
    async def _retryable(_req: Request, _exc: pgd.errors.RetryablePgError) -> JSONResponse:
        return JSONResponse({"detail": "Transient database contention"}, status_code=503)

    @app.get("/healthz")
    async def healthz(pool: PoolDep) -> HealthResponse:
        report = await pgd.doctor(pool)
        stats = pool.stats()
        return HealthResponse(
            ok=report.ok,
            open_conns=stats.connections_open,
            prepared_hit_ratio=stats.prepared_hit_ratio,
        )

    @app.get("/tenants/{tenant_id}/guests/{guest_id}")
    async def get_tenant_guest(tenant_id: str, guest_id: int, pool: PoolDep) -> GuestSummaryOut:
        async with pool.read_transaction(
            pgd.TxOptions(local_settings={"app.tenant_id": tenant_id})
        ) as tx:
            return await tx.one(
                pgd.select(DormGuest)
                .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
                .where(DormGuest.guest_id == guest_id)
                .into(GuestSummaryOut)
            )

    return app


# --- /doc:prod_fastapi_lifespan ---


# --- doc:prod_fastapi_typed_routes ---
class PatchGuestOut(BaseModel):
    guest_id: int
    email: str
    phone: str | None


class ScoreOut(BaseModel):
    guest_id: int
    email: str
    email_len: int


class GuestDashboardOut(BaseModel):
    guest: GuestSummaryOut
    review_count: int


def register_typed_guest_routes(app: FastAPI) -> None:
    @app.post("/guests", status_code=201)
    async def create_guest(body: pgd.Create[DormGuest], pool: PoolDep) -> DormGuest:
        # Table.__get_pydantic_core_schema__ serializes Guest directly and auto-redacts secret=True.
        return await pool.one(pgd.insert(DormGuest).values(body).returning(DormGuest))

    @app.patch("/guests/{guest_id}")
    async def patch_guest(
        guest_id: int, body: pgd.Patch[DormGuest], pool: PoolDep
    ) -> PatchGuestOut:
        return await pool.one(
            pgd.update(DormGuest)
            .patch(body)
            .where(DormGuest.guest_id == guest_id)
            .returning(DormGuest.guest_id, DormGuest.email, DormGuest.phone)
            .into(PatchGuestOut)
        )

    @app.get("/guests/{guest_id}/score")
    async def get_guest_score(guest_id: int, pool: PoolDep) -> ScoreOut:
        # .columns(..., expr.alias(...)).into(ScoreOut) eliminates positional tuple unpacking!
        return await pool.one(
            pgd.select(DormGuest)
            .columns(
                DormGuest.guest_id,
                DormGuest.email,
                pgd.func("length", DormGuest.email, returns=int).alias("email_len"),
            )
            .where(DormGuest.guest_id == guest_id)
            .into(ScoreOut)
        )

    @app.get("/guests/{guest_id}/dashboard")
    async def get_guest_dashboard(guest_id: int, pool: PoolDep) -> GuestDashboardOut:
        # Fuse multiple typed queries into 1 RTT with pool.pipeline() + .into(ResponseModel).
        async with pool.pipeline() as pipe:
            h_guest = pipe.add(
                pgd.select(DormGuest)
                .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
                .where(DormGuest.guest_id == guest_id)
                .into(GuestSummaryOut)
            )
            h_reviews = pipe.scalar(
                pgd.select(DormGuestReview)
                .columns(pgd.fn.count())
                .where(DormGuestReview.guest_id == guest_id)
            )
        return GuestDashboardOut(guest=h_guest.one(), review_count=int(h_reviews.scalar() or 0))

    @app.get("/guests/{guest_id}/raw.json")
    async def get_guest_raw_json(guest_id: int, pool: PoolDep) -> Response:
        # Zero Python row hydration: PostgreSQL aggregates UTF-8 JSON directly (JsonMode.SERVER).
        payload = await pool.json_one(pgd.select(DormGuest).where(DormGuest.guest_id == guest_id))
        return Response(content=payload, media_type="application/json")


# --- /doc:prod_fastapi_typed_routes ---


# --- doc:prod_fastapi_dual_pool ---
class DualHealthResponse(BaseModel):
    ok: bool
    tx_open_conns: int
    direct_open_conns: int


@asynccontextmanager
async def pgbouncer_lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # Route HTTP queries through PgBouncer (tx) and LISTEN/advisory locks/DDL through direct.
    dual = await pgd.DualPool.connect(
        "postgresql://app:pass@pgbouncer.internal:6432/dorm",
        "postgresql://app:pass@postgres.internal:5432/dorm",
    )
    app.state.db = dual
    try:
        yield
    finally:
        dual.drain()
        await dual.close()


def get_dual_pool(request: Request) -> pgd.DualPool:
    dual: pgd.DualPool = request.app.state.db
    return dual


type DualPoolDep = Annotated[pgd.DualPool, Depends(get_dual_pool)]


def create_pgbouncer_app() -> FastAPI:
    app = FastAPI(lifespan=pgbouncer_lifespan)

    @app.get("/healthz")
    async def dual_healthz(db: DualPoolDep) -> DualHealthResponse:
        report = await pgd.doctor(db.direct)
        stats: pgt.DualPoolStats = db.stats()
        return DualHealthResponse(
            ok=report.ok,
            tx_open_conns=stats.tx.connections_open,
            direct_open_conns=stats.direct.connections_open,
        )

    @app.get("/guests/{guest_id}")
    async def get_guest_via_pooler(guest_id: int, db: DualPoolDep) -> GuestSummaryOut:
        return await db.one(
            pgd.select(DormGuest)
            .columns(DormGuest.guest_id, DormGuest.email, DormGuest.full_name)
            .where(DormGuest.guest_id == guest_id)
            .into(GuestSummaryOut)
        )

    return app


# --- /doc:prod_fastapi_dual_pool ---


async def test_production_fastapi_typed_routes_live(pg_db: TestDB) -> None:
    """Verify every typed FastAPI route from docs/guide/production-apps.md against live PG."""
    await pg_db.create_all(*ACT1_TABLES, DormGuestReview)
    app = create_app()
    register_typed_guest_routes(app)
    app.state.pool = pg_db

    pgb_app = create_pgbouncer_app()
    assert "/healthz" in pgb_app.openapi()["paths"]

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        health = await client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["ok"] is True

        created = await client.post(
            "/guests",
            json={"email": "maya@dorm.pt", "first_name": "Maya", "last_name": "Lisbon"},
        )
        assert created.status_code == 201
        guest_id = created.json()["guest_id"]
        assert created.json()["full_name"] == "Maya Lisbon"

        patched = await client.patch(f"/guests/{guest_id}", json={"phone": "+351-555-0100"})
        assert patched.status_code == 200
        assert patched.json() == {
            "guest_id": guest_id,
            "email": "maya@dorm.pt",
            "phone": "+351-555-0100",
        }

        score = await client.get(f"/guests/{guest_id}/score")
        assert score.status_code == 200
        assert score.json() == {
            "guest_id": guest_id,
            "email": "maya@dorm.pt",
            "email_len": len("maya@dorm.pt"),
        }

        dash = await client.get(f"/guests/{guest_id}/dashboard")
        assert dash.status_code == 200
        assert dash.json() == {
            "guest": {"guest_id": guest_id, "email": "maya@dorm.pt", "full_name": "Maya Lisbon"},
            "review_count": 0,
        }

        raw = await client.get(f"/guests/{guest_id}/raw.json")
        assert raw.status_code == 200
        assert raw.json()["email"] == "maya@dorm.pt"

        tenant = await client.get(f"/tenants/lisbon/guests/{guest_id}")
        assert tenant.status_code == 200
        assert tenant.json()["full_name"] == "Maya Lisbon"


async def test_home_sql_branch_coverage_showcase(
    pg_db: TestDB,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the Home hero SQL AST branch coverage snippet live against PostgreSQL."""
    Guest = DormGuest
    GuestReview = DormGuestReview

    pool: pgd.Pool = pg_db
    await pool.create_all(*ACT1_TABLES, GuestReview)
    ada = await pool.one(
        pgd.insert(Guest)
        .values(
            Guest(
                email="ada@lisbon.pt",
                first_name="Ada",
                last_name="Lisbon",
                peanut_points=80,
            )
        )
        .returning(Guest)
    )
    await pool.execute(
        pgd.insert(GuestReview).values(
            GuestReview(
                guest_id=ada.guest_id,
                title="Great stay",
                body="Warm floor",
                score=Decimal("5.0"),
            )
        )
    )

    # --- doc:home_sql_cov_showcase ---
    # 1 VIP with a review → 100% Python coverage, yet half the SQL never ran:
    tier = pgd.case((Guest.peanut_points >= 50, pgd.lit("vip")), else_=pgd.lit("std"))
    query = (
        pgd.select(Guest)
        .left_join(GuestReview)
        .columns(Guest.email, tier, pgd.fn.coalesce(GuestReview.title, pgd.lit("none")))
        .where(Guest.peanut_points >= 10)
    )

    with sql_coverage() as cov:
        rows = await pool.all(query)  # [('ada@lisbon.pt', 'vip', 'Great stay')]

    q = cov.report().queries[0]
    print(f"SQL: {q.covered_count}/{q.total_count} ({q.coverage_pct:.0f}%)")
    # => SQL: 4/8 (50%)
    for b in q.missed_branches:
        print(f"  MISS {b.kind}:{b.outcome} — {b.sql_fragment}")
        # =>   MISS join_match:unmatched — LEFT JOIN guest_review
        # =>   MISS where_predicate:false — guest.peanut_points >= $1
        # =>   MISS case_arm:else — ELSE $1
        # =>   MISS coalesce_arg:arg[1] — $1
    # --- /doc:home_sql_cov_showcase ---

    assert rows == [("ada@lisbon.pt", "vip", "Great stay")]
    captured = capsys.readouterr().out.splitlines()
    assert captured == [
        "SQL: 4/8 (50%)",
        "  MISS join_match:unmatched — LEFT JOIN guest_review",
        "  MISS where_predicate:false — guest.peanut_points >= $1",
        "  MISS case_arm:else — ELSE $1",
        "  MISS coalesce_arg:arg[1] — $1",
    ]
    with pytest.raises(AssertionError, match=r"50\.0% \(4/8\)"):
        assert_sql_cov(cov.report(), fail_under=100.0)

    # Adding an unreviewed non-VIP guest and a filtered-out guest proves 8/8 (100%).
    await pool.execute(
        pgd.insert_many(
            Guest,
            [
                Guest(
                    email="ben@porto.pt",
                    first_name="Ben",
                    last_name="Porto",
                    peanut_points=20,
                ),
                Guest(
                    email="hold@faro.pt",
                    first_name="Hold",
                    last_name="Faro",
                    peanut_points=0,
                ),
            ],
        )
    )
    with sql_coverage() as cov_full:
        full_rows = await pool.all(query)
    assert sorted(full_rows) == [
        ("ada@lisbon.pt", "vip", "Great stay"),
        ("ben@porto.pt", "std", "none"),
    ]
    assert_sql_cov(cov_full.report(), fail_under=100.0)


async def test_house_rules_explain_guardrails_snippet(
    pg_db: TestDB,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the Planner Guardrails snippet in docs/guide/house-rules-and-errors.md live on PG."""
    Guest = DormGuest
    pool: pgd.Pool = pg_db
    await pool.create_all(*ACT1_TABLES)
    await pool.execute(
        pgd.insert_many(
            Guest,
            [
                Guest(email=f"g{i}@dorm.pt", first_name="G", last_name=f"Name{i:02d}")
                for i in range(10)
            ],
        )
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    lookup = (
        pgd.select(Guest)
        .columns(Guest.last_name, Guest.guest_id)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > ("Name02", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )

    # --- doc:house_rules_explain_guardrails ---
    plan = await pool.explain(
        lookup,
        pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True),
    )
    plan.assert_no_seq_scan()
    plan.assert_index_only_scan(dir_idx)
    plan.assert_no_temp_spill()
    assert plan.execution_time_ms is not None
    assert plan.shared_hit_blocks is not None
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Only Scan using ix__guest__last_name__guest_id__hlopfa on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Name02'::text, '0'::bigint))
    # --- /doc:house_rules_explain_guardrails ---

    captured = capsys.readouterr().out.splitlines()
    assert captured == [
        "Limit",
        f"  -> [Outer] Index Only Scan using {dir_idx} on guest",
        "       index_cond: (ROW(last_name, guest_id) > ROW('Name02'::text, '0'::bigint))",
    ]
