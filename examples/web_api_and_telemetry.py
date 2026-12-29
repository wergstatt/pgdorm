# FastAPI booking desk with lifespan pool, Depends(get_pool), exception handlers,
# pgd.Create[T], pgd.Patch[T], OpenAPI schema check, zero-hydration pool.json(), and pool.stats().

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import pgdorm as pgd
from schema import ACT1_TABLES, DATABASE_URL, Guest, Species

SCHEMA = "ex_web_api_and_telemetry"


class PatchGuestOut(BaseModel):
    full_name: str
    phone: str | None
    dirty_fields: list[str]


def get_pool(request: Request) -> pgd.Pool:
    # Extract the lifespan-managed pgdorm Pool from FastAPI application state.
    pool = request.app.state.pool
    assert isinstance(pool, pgd.Pool)
    return pool


type PoolDep = Annotated[pgd.Pool, Depends(get_pool)]


def build_app(dsn: str | None = None, *, pool: pgd.Pool | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        if pool is not None:
            app.state.pool = pool
            yield
            return
        assert dsn is not None
        managed = await pgd.Pool.connect(
            dsn, config=pgd.PoolConfig(application_name="dorm-desk-api")
        )
        app.state.pool = managed
        try:
            yield
        finally:
            await managed.close()

    app = FastAPI(title="The Elephant Dormitory Desk API", lifespan=lifespan)

    @app.exception_handler(pgd.errors.NoResultError)
    async def handle_not_found(_request: Request, exc: pgd.errors.NoResultError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(pgd.errors.UniqueViolationError)
    async def handle_conflict(
        _request: Request, exc: pgd.errors.UniqueViolationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={"detail": f"conflict on {exc.constraint_name or 'unique constraint'}"},
        )

    @app.post("/guests")
    async def create_guest(body: pgd.Create[Guest], db: PoolDep) -> Guest:
        return await db.insert(body, tag="api.create_guest")

    @app.get("/guests/by-badge/{public_id}")
    async def get_guest_by_badge(public_id: UUID, db: PoolDep) -> Guest:
        guest = await db.get(Guest.public_id, public_id)
        if guest is None:
            raise pgd.errors.NoResultError(f"Guest badge {public_id} not found")
        return guest

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pgd.Patch[Guest], db: PoolDep) -> PatchGuestOut:
        updated = await db.update(guest_id, body, tag="api.patch_guest")
        return PatchGuestOut(
            full_name=updated.full_name,
            phone=updated.phone,
            dirty_fields=list(body.dirty_fields()),
        )

    @app.get("/guests-raw")
    async def list_guests_raw(db: PoolDep) -> Response:
        # Aggregates UTF-8 JSON bytes directly in PostgreSQL (JsonMode.SERVER default).
        payload = await db.json(
            pgd.select(Guest).order_by(Guest.guest_id.asc()).tag("api.list_guests_raw")
        )
        return Response(content=payload, media_type="application/json")

    return app


async def exercise_desk_api(pool: pgd.Pool) -> None:
    app = build_app(pool=pool)
    transport = httpx.ASGITransport(app=app)
    before = pool.stats()

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://dorm") as client,
    ):
        # 1. POST Create[Guest] -> validates JSON, skips identity/generated cols, returns Guest.
        guest_payload = {
            "email": "Raja@Savanna.ORG",
            "first_name": "Raja",
            "last_name": "Ngorongoro",
            "species_type_id": int(Species.SAVANNA),
            "country": "TZ",
        }
        r_post = await client.post("/guests", json=guest_payload)
        created = r_post.json()
        print(
            f"POST /guests -> {r_post.status_code} {created['full_name']} "
            f"({created['email']}) badge={created['public_id']}"
        )
        # => POST /guests -> 200 Raja Ngorongoro (raja@savanna.org) badge=<UUIDv7>

        # 2. Duplicate email -> @app.exception_handler(pgd.errors.UniqueViolationError) returns 409.
        r_dup = await client.post("/guests", json=guest_payload)
        assert r_dup.status_code == 409
        print(f"POST /guests (dup) -> {r_dup.status_code}")
        # => POST /guests (dup) -> 409

        # 3. PATCH Patch[Guest] -> tracks exact dirty fields; omitted cols stay UNSET.
        r_patch = await client.patch(
            f"/guests/{created['guest_id']}",
            json={"phone": "+255 754 000 111"},
        )
        patched = r_patch.json()
        print(f"PATCH /guests -> dirty={patched['dirty_fields']} phone={patched['phone']}")
        # => PATCH /guests -> dirty=['phone'] phone=+255 754 000 111

        # 4. PATCH clearing a nullable field -> explicit null sets phone=None, omitted cols UNSET.
        r_clear = await client.patch(f"/guests/{created['guest_id']}", json={"phone": None})
        cleared = r_clear.json()
        assert cleared["dirty_fields"] == ["phone"]
        assert cleared["phone"] is None
        print(f"PATCH /guests (clear) -> dirty={cleared['dirty_fields']} phone={cleared['phone']}")
        # => PATCH /guests (clear) -> dirty=['phone'] phone=None

        # 5. Missing guest -> @app.exception_handler(pgd.errors.NoResultError) returns 404.
        r_miss = await client.patch("/guests/999999", json={"phone": "+255 000"})
        assert r_miss.status_code == 404
        print(f"PATCH /guests/999999 -> {r_miss.status_code}")
        # => PATCH /guests/999999 -> 404

        # 6. GET /guests/by-badge/{public_id} -> typed unique-column lookup via db.get().
        r_badge = await client.get(f"/guests/by-badge/{created['public_id']}")
        assert r_badge.status_code == 200
        assert r_badge.json()["email"] == "raja@savanna.org"
        print(f"GET /guests/by-badge -> {r_badge.status_code} {r_badge.json()['full_name']}")
        # => GET /guests/by-badge -> 200 Raja Ngorongoro

        # 7. GET /guests-raw -> zero-hydration JSON bytes aggregated directly in PostgreSQL.
        r_raw = await client.get("/guests-raw")
        raw_rows = r_raw.json()
        print(f"GET /guests-raw -> {r_raw.status_code} ({len(raw_rows)} guest in wire JSON)")
        # => GET /guests-raw -> 200 (1 guest in wire JSON)

        # 8. GET /openapi.json -> verify OpenAPI schema from pgd.Create[T] / pgd.Patch[T].
        r_spec = await client.get("/openapi.json")
        assert r_spec.status_code == 200
        spec = r_spec.json()
        assert {
            "/guests",
            "/guests/by-badge/{public_id}",
            "/guests/{guest_id}",
            "/guests-raw",
        } <= set(spec["paths"])
        create_schema = spec["components"]["schemas"]["GuestCreate"]
        assert "email" in create_schema["properties"]
        assert "guest_id" not in create_schema["properties"]
        assert "full_name" not in create_schema["properties"]
        print(
            f"GET /openapi.json -> {r_spec.status_code} "
            f"({len(spec['paths'])} paths, GuestCreate excludes server cols)"
        )
        # => GET /openapi.json -> 200 (4 paths, GuestCreate excludes server cols)

    after = pool.stats()
    delta_q = after.queries_executed - before.queries_executed
    print(f"pool telemetry: +{delta_q} queries executed, open_conns={after.connections_open}")
    # => pool telemetry: +7 queries executed, open_conns=1


async def preflight_doctor_and_n_plus_one(pool: pgd.Pool) -> None:
    # 1. Pre-flight check: verify PG engine baseline, protocol, and rolled-back write probes.
    report = await pgd.doctor(pool, write_probe=True)
    assert report.ok
    print(f"doctor pre-flight: ok={report.ok} ({len(report.checks)} checks passed)")
    # => doctor pre-flight: ok=True (8 checks passed)

    # 2. Catch an accidental N+1 query loop before launch with trace().n_plus_1_patterns().
    async with pool.trace() as tr:
        for _ in range(3):
            await pool.all(pgd.select(Guest).where(Guest.email == "raja@savanna.org"))
    patterns = tr.n_plus_1_patterns(threshold=3)
    assert len(patterns) == 1
    print(f"N+1 detector flagged: {patterns[0].count}x same SQL shape")
    # => N+1 detector flagged: 3x same SQL shape


async def setup(pool: pgd.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)


async def run(pool: pgd.Pool) -> None:
    await exercise_desk_api(pool)
    await preflight_doctor_and_n_plus_one(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(
        DATABASE_URL,
        search_path=SCHEMA,
        config=pgd.PoolConfig(application_name="dorm-desk-api"),
    )
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
