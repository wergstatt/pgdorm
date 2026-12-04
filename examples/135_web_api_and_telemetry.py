# FastAPI booking desk with pg.Create[T], pg.Patch[T], zero-hydration pool.json(), and pool.stats().

import asyncio

import httpx
from fastapi import FastAPI, Response
from pydantic import BaseModel

import pgdorm as pg
from schema import ACT1_TABLES, DATABASE_URL, Guest, Species

SCHEMA = "ex_web_api_and_telemetry"


class PatchGuestOut(BaseModel):
    full_name: str
    phone: str | None
    dirty_fields: list[str]


def build_app(pool: pg.Pool) -> FastAPI:
    app = FastAPI(title="The Elephant Dormitory Desk API")

    @app.post("/guests")
    async def create_guest(body: pg.Create[Guest]) -> Guest:
        return await pool.one(
            pg.insert(Guest).values(body).returning(Guest).tag("api.create_guest")
        )

    @app.patch("/guests/{guest_id}")
    async def patch_guest(guest_id: int, body: pg.Patch[Guest]) -> PatchGuestOut:
        updated = await pool.one(
            pg.update(Guest)
            .patch(body)
            .where(Guest.guest_id == guest_id)
            .returning(Guest)
            .tag("api.patch_guest")
        )
        return PatchGuestOut(
            full_name=updated.full_name,
            phone=updated.phone,
            dirty_fields=list(body.dirty_fields()),
        )

    @app.get("/guests-raw")
    async def list_guests_raw() -> Response:
        # Encodes PG binary wire rows straight to UTF-8 JSON bytes in Rust (zero Python hydration).
        payload = await pool.json(
            pg.select(Guest).order_by(Guest.guest_id.asc()).tag("api.list_guests_raw")
        )
        return Response(content=payload, media_type="application/json")

    return app


async def exercise_desk_api(pool: pg.Pool) -> None:
    app = build_app(pool)
    transport = httpx.ASGITransport(app=app)
    before = pool.stats()

    async with httpx.AsyncClient(transport=transport, base_url="http://dorm") as client:
        # 1. POST Create[Guest] -> validates JSON, skips identity/generated cols, returns Guest.
        r_post = await client.post(
            "/guests",
            json={
                "email": "Raja@Savanna.ORG",
                "first_name": "Raja",
                "last_name": "Ngorongoro",
                "species_type_id": int(Species.SAVANNA),
                "country": "TZ",
            },
        )
        created = r_post.json()
        print(
            f"POST /guests -> {r_post.status_code} {created['full_name']} "
            f"({created['email']}) badge={created['public_id']}"
        )
        # => POST /guests -> 200 Raja Ngorongoro (raja@savanna.org) badge=<UUIDv7>

        # 2. PATCH Patch[Guest] -> tracks exact dirty fields; omitted cols stay UNSET.
        r_patch = await client.patch(
            f"/guests/{created['guest_id']}",
            json={"phone": "+255 754 000 111"},
        )
        patched = r_patch.json()
        print(f"PATCH /guests -> dirty={patched['dirty_fields']} phone={patched['phone']}")
        # => PATCH /guests -> dirty=['phone'] phone=+255 754 000 111

        # 3. GET /guests-raw -> zero-hydration JSON bytes encoded in Rust from PG binary wire.
        r_raw = await client.get("/guests-raw")
        raw_rows = r_raw.json()
        print(f"GET /guests-raw -> {r_raw.status_code} ({len(raw_rows)} guest in wire JSON)")
        # => GET /guests-raw -> 200 (1 guest in wire JSON)

    after = pool.stats()
    delta_q = after.queries_executed - before.queries_executed
    print(f"pool telemetry: +{delta_q} queries executed, open_conns={after.connections_open}")
    # => pool telemetry: +3 queries executed, open_conns=1


async def preflight_doctor_and_n_plus_one(pool: pg.Pool) -> None:
    # 1. Pre-flight check: verify PG engine baseline, protocol, and rolled-back write probes.
    report = await pg.doctor(pool, write_probe=True)
    assert report.ok
    print(f"doctor pre-flight: ok={report.ok} ({len(report.checks)} checks passed)")
    # => doctor pre-flight: ok=True (13 checks passed)

    # 2. Catch an accidental N+1 query loop before launch with trace().n_plus_1_patterns().
    async with pool.trace() as tr:
        for _ in range(3):
            await pool.all(pg.select(Guest).where(Guest.email == "raja@savanna.org"))
    patterns = tr.n_plus_1_patterns(threshold=3)
    assert len(patterns) == 1
    print(f"N+1 detector flagged: {patterns[0].count}x same SQL shape")
    # => N+1 detector flagged: 3x same SQL shape


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    await exercise_desk_api(pool)
    await preflight_doctor_and_n_plus_one(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
