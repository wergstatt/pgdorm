# Testing your pgdorm app: RTT budgets, EXPLAIN index assertions, SQL checks, and live ERDs.

import asyncio

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Room

SCHEMA = "ex_testing_your_app"


async def verify_app_invariants(pool: pg.Pool, dorm_id: int) -> None:
    # 1. Static SQL shape & pg_stat_statements operation tag check (no DB needed).
    lookup_q = (
        pg.select(Guest)
        .where(Guest.email.in_any(["jumbo@savanna.org", "bram@tundra.org"]))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .tag("desk.lookup_herd")
    )
    compiled = pool.compile(lookup_q)
    assert "ANY($1)" in compiled.sql
    assert compiled.sql.endswith("/* op:desk.lookup_herd */")
    print(f"SQL tag verified: {compiled.op_tag}")
    # => SQL tag verified: desk.lookup_herd

    # 2. Enforce strict 1-RTT budgets in CI with pool.trace().
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h_dorm = pipe.add(pg.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
        h_rooms = pipe.add(pg.select(Room).where(Room.dormitory_id == dorm_id))
        h_guests = pipe.add(lookup_q)
    assert tr.rtts == 1
    assert h_dorm.one().code == "LIS"
    assert len(h_rooms.all()) == 12
    assert len(h_guests.all()) == 2
    print(f"pipeline budget verified: {tr.statement_count} statements in {tr.rtts} RTT")
    # => pipeline budget verified: 3 statements in 1 RTT

    # 3. Verify PostgreSQL chooses your index (disable_seqscan=True catches silent Seq Scans).
    dir_q = (
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(dir_q, disable_seqscan=True)
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    print(f"planner index verified: {dir_idx in plan.summary()}")
    # => planner index verified: True

    # 4. Generate a deterministic pure-Rust SVG ERD straight from your Python models.
    svg = pg.to_svg_erd(*ACT1_TABLES)
    assert svg.startswith("<svg") and "guest" in svg
    print(f"ERD generated from {len(ACT1_TABLES)} tables (valid_svg={svg.startswith('<svg')})")
    # => ERD generated from 7 tables (valid_svg=True)


async def run(pool: pg.Pool) -> None:
    await pool.create_all(*ACT1_TABLES)
    dorm, _, _ = await seed_lisbon_dorm(pool)
    await verify_app_invariants(pool, dorm.dormitory_id)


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
