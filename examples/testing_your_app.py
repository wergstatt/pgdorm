# Testing your pgdorm app: pgdorm.testing helpers, RTT budgets, EXPLAIN proofs, and template DBs.

import asyncio
import os

import pgdorm as pg
from _seed import seed_lisbon_dorm
from pgdorm.testing import (
    PG18_IMAGE,
    PG19_IMAGE,
    PgContainerInfo,
    SnapshotValue,
    TemplateDatabase,
    TestDB,
    assert_compiles,
    assert_sql_cov,
    compile_query,
    isolated_db,
    make_db_fixtures,
    make_syrupy_extension,
    normalize_sql_for_docs,
    postgres_container,
    reset_tables,
    sql_coverage,
)
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, Guest, Region, Room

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

    # 2. Enforce strict 1-RTT budgets in CI with pool.trace() + structural SQL branch coverage.
    with sql_coverage() as cov:
        async with pool.trace() as tr, pool.pipeline() as pipe:
            h_dorm = pipe.add(pg.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
            h_rooms = pipe.add(pg.select(Room).where(Room.dormitory_id == dorm_id))
            h_guests = pipe.add(lookup_q)
    assert tr.rtts == 1
    assert h_dorm.one().code == "LIS"
    assert len(h_rooms.all()) == 12
    assert len(h_guests.all()) == 2
    cov_report = cov.report()
    assert cov_report.probe_error_queries == ()
    assert_sql_cov(cov_report, fail_under=50.0)
    print(
        f"pipeline budget verified: {tr.statement_count} statements in {tr.rtts} RTT "
        f"(sql branches {cov_report.covered_branches}/{cov_report.total_branches})"
    )
    # => pipeline budget verified: 3 statements in 1 RTT (sql branches 4/6)

    # 3. Verify PostgreSQL chooses your index, never spills to disk, and prints a clean plan tree.
    dir_q = (
        pg.select(Guest)
        .where(pg.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(
        dir_q, pg.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True)
    )
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    plan.assert_no_temp_spill()
    assert plan.execution_time_ms is not None and plan.shared_hit_blocks is not None
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Scan using ix__guest__last_name__guest_id__hlopfa on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Kalahari'::text, '0'::bigint))

    # 4. Generate a deterministic pure-Rust SVG ERD straight from your Python models.
    svg = pg.to_svg_erd(*ACT1_TABLES)
    assert svg.startswith("<svg") and "guest" in svg
    print(f"ERD generated from {len(ACT1_TABLES)} tables (valid_svg={svg.startswith('<svg')})")
    # => ERD generated from 7 tables (valid_svg=True)


async def verify_testing_toolkit(pool: pg.Pool) -> None:
    # 5. Offline SQL compilation & assertions with pgdorm.testing (zero DB needed).
    assert pg.__version__
    probe_q = (
        pg.select(Dormitory)
        .columns(Dormitory.code)
        .where(Dormitory.country == "PT")
        .order_by(Dormitory.code.asc())
    )
    compiled = compile_query(probe_q)
    assert_compiles(
        probe_q,
        compiled.sql,
        param_types=("VARCHAR(2)",),
        cacheable=True,
    )
    normalized = normalize_sql_for_docs('SELECT code FROM "t_abcdef012345".dormitory')
    assert normalized == "SELECT code FROM dormitory"
    print(f"offline compile verified: {compiled.param_types} ({normalized})")
    # => offline compile verified: ('VARCHAR(2)',) (SELECT code FROM dormitory)

    # 6. Typed Syrupy snapshot extension, 3-line pytest fixtures & PG 18/19 container helpers.
    snapshot_ext = make_syrupy_extension()
    sample_snap: SnapshotValue = normalized
    assert isinstance(sample_snap, str)
    db_fixtures = make_db_fixtures(pg.Registry(*ACT1_TABLES))
    assert set(db_fixtures) == {"pg_dsn", "pg_template", "db"}
    container = postgres_container(image=PG19_IMAGE)
    assert container.image == PG19_IMAGE and PG18_IMAGE != PG19_IMAGE
    info = PgContainerInfo(
        major_version=19,
        host="127.0.0.1",
        port=5432,
        user=container.username,
        password=container.password,
        database=container.dbname,
    )
    assert info.dsn.startswith("postgresql://")
    print(f"testing helpers ready: {snapshot_ext.__name__} / {container.image}")
    # => testing helpers ready: PgdormSnapshotExtension / postgres:19-alpine

    # 7. Clone a session-scoped TemplateDatabase, run 1-RTT reset_tables, and use isolated_db.
    dsn = os.environ.get("DATABASE_URL", DATABASE_URL)
    test_db = TestDB(pool, schema=SCHEMA)
    assert test_db.schema == SCHEMA
    async with TemplateDatabase(dsn, tables=ACT1_TABLES) as tpl, tpl.clone() as db:
        await seed_lisbon_dorm(db)
        async with db.trace() as tr:
            cleared = await reset_tables(db, *ACT1_TABLES)
        assert tr.rtts == 1
        assert "guest" in cleared
        assert "species_type" not in cleared
        assert await db.all(pg.select(Guest)) == []
        print(
            f"template clone reset: {len(cleared)} tables cleared in {tr.rtts} RTT "
            f"(template_ready={tpl.name is not None})"
        )
        # => template clone reset: 4 tables cleared in 1 RTT (template_ready=True)

    async with isolated_db(dsn, tables=(Region,)) as iso:
        await iso.insert(Region(code="EU", name="Europe"))
        print(f"isolated_db rows={len(await iso.all(pg.select(Region)))}")
        # => isolated_db rows=1


async def setup(pool: pg.Pool) -> int:
    await pool.create_all(*ACT1_TABLES)
    dorm, _, _ = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id


async def run(pool: pg.Pool, dorm_id: int) -> None:
    await verify_app_invariants(pool, dorm_id)
    await verify_testing_toolkit(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        dorm_id = await setup(pool)
        await run(pool, dorm_id)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
