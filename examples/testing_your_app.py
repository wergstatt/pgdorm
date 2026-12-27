# Testing your pgdorm app: pgdorm.testing helpers, RTT budgets, EXPLAIN proofs, and template DBs.

import asyncio
import os
from uuid import UUID

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from pgdorm.testing import (
    PG18_IMAGE,
    PG19_IMAGE,
    Factory,
    Matcher,
    PgContainerInfo,
    SnapshotValue,
    TemplateDatabase,
    TestDB,
    VetReport,
    VetViolation,
    any_of,
    anything,
    assert_compiles,
    assert_matches,
    assert_sql_cov,
    assert_wire,
    build,
    compile_query,
    contains,
    create,
    each,
    ge,
    gt,
    has_length,
    instance_of,
    is_,
    isolated_db,
    le,
    lt,
    make_db_fixtures,
    make_factory,
    make_syrupy_extension,
    matching,
    ne,
    normalize_sql_for_docs,
    not_none,
    postgres_container,
    reset_tables,
    sql_coverage,
    unordered,
    vet_plans,
)
from schema import (
    ACT1_TABLES,
    DATABASE_URL,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    Room,
    SpeciesType,
)

SCHEMA = "ex_testing_your_app"


async def verify_app_invariants(pool: pgd.Pool, dorm_id: int) -> None:
    # 1. Static SQL shape & pg_stat_statements operation tag check (no DB needed).
    lookup_q = (
        pgd.select(Guest)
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
            h_dorm = pipe.add(pgd.select(Dormitory).where(Dormitory.dormitory_id == dorm_id))
            h_rooms = pipe.add(pgd.select(Room).where(Room.dormitory_id == dorm_id))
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
        pgd.select(Guest)
        .where(pgd.tuple_(Guest.last_name, Guest.guest_id) > ("Kalahari", 0))
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .limit(5)
    )
    dir_idx = next(
        i.name for i in Guest.__pg_resolved_indexes__ if i.columns == ("last_name", "guest_id")
    )
    plan = await pool.explain(
        dir_q, pgd.ExplainOptions(disable_seqscan=True, analyze=True, buffers=True)
    )
    plan.assert_no_seq_scan()
    plan.assert_uses_index(dir_idx)
    plan.assert_no_temp_spill()
    assert plan.execution_time_ms is not None and plan.shared_hit_blocks is not None
    print(plan.format_structure())
    # => Limit
    # =>   -> [Outer] Index Scan using ix__guest__last_name__guest_id__itmxwe on guest
    # =>        index_cond: (ROW(last_name, guest_id) > ROW('Kalahari'::text, '0'::bigint))

    # 4. Generate a deterministic pure-Python SVG ERD straight from your Python models.
    svg = pgd.to_svg_erd(*ACT1_TABLES)
    assert svg.startswith("<svg") and "guest" in svg
    print(f"ERD generated from {len(ACT1_TABLES)} tables (valid_svg={svg.startswith('<svg')})")
    # => ERD generated from 7 tables (valid_svg=True)


async def verify_testing_toolkit(pool: pgd.Pool) -> None:
    # 5. Offline SQL compilation & assertions with pgdorm.testing (zero DB needed).
    assert pgd.__version__
    probe_q = (
        pgd.select(Dormitory)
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
    db_fixtures = make_db_fixtures(pgd.Registry(*ACT1_TABLES))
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
        async with assert_wire(db, rtts=1) as tr:
            cleared = await reset_tables(db, *ACT1_TABLES)
        assert "guest" in cleared
        assert "species_type" not in cleared
        assert await db.all(pgd.select(Guest)) == []
        print(
            f"template clone reset: {len(cleared)} tables cleared in {tr.rtts} RTT "
            f"(template_ready={tpl.name is not None})"
        )
        # => template clone reset: 4 tables cleared in 1 RTT (template_ready=True)

        # 8. Graph-aware test factories & composable matchers against live PostgreSQL.
        unsaved_guest = build(Guest, first_name="Maya", last_name="Savanna")
        assert_matches(unsaved_guest, first_name="Maya", last_name="Savanna", email=contains("@"))
        saved_guest = await create(db, Guest, first_name="Maya", peanut_points=250)
        valid_id: Matcher = not_none() & gt(0)
        assert_matches(
            saved_guest,
            instance_of(
                Guest,
                guest_id=valid_id,
                public_id=instance_of(UUID),
                email=(
                    contains("@example.test")
                    & ~contains(" ")
                    & matching(str.islower, label="lowercase")
                ),
                species_type_id=is_(SpeciesType.SAVANNA),
                loyalty_tier_type_id=any_of(LoyaltyTierType.CALF, LoyaltyTierType.GOLD),
                peanut_points=ge(200) & lt(500),
                phone=anything(),
            ),
        )
        room_factory: Factory[Room] = make_factory(
            Room, defaults={"amenities": ["mud_bath", "reinforced_floor"]}
        )
        rooms = await room_factory.create_many(
            db, [{"number": "R-101", "max_guests": 2}, {"number": "R-102", "max_guests": 4}]
        )
        assert_matches(
            rooms,
            each(
                dormitory_id=rooms[0].dormitory_id,
                max_guests=ge(1) & le(8),
                out_of_service=ne(True),
                amenities=has_length(2) & contains("mud_bath"),
            ),
        )
        assert_matches([r.number for r in rooms], unordered(["R-102", "R-101"]))
        print(f"factories & matchers verified: {len(rooms)} rooms in 1 shared dorm")
        # => factories & matchers verified: 2 rooms in 1 shared dorm

    async with isolated_db(dsn, tables=(Region,)) as iso:
        created_region = await iso.insert(Region(code="EU", name="Europe"))
        assert_matches(created_region, {"code": "EU", "name": "Europe"})
        vet: VetReport = await vet_plans(
            iso,
            [pgd.select(Region).where(Region.code == "EU")],
            policy=pgd.ExplainPolicy(forbid_seq_scan=True),
            options=pgd.ExplainOptions(disable_seqscan=True),
        )
        assert vet.ok and all(isinstance(v, VetViolation) for v in vet.violations)
        print(f"isolated_db rows={len(await iso.all(pgd.select(Region)))}")
        # => isolated_db rows=1


async def setup(pool: pgd.Pool) -> int:
    await pool.create_all(*ACT1_TABLES)
    dorm, _, _ = await seed_lisbon_dorm(pool)
    return dorm.dormitory_id


async def run(pool: pgd.Pool, dorm_id: int) -> None:
    await verify_app_invariants(pool, dorm_id)
    await verify_testing_toolkit(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        dorm_id = await setup(pool)
        await run(pool, dorm_id)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
