"""Live PostgreSQL tests for `TemplateDatabase`, `isolated_db`, `reset_tables`, and leak checks."""

import contextlib
import importlib
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import pytest

import pgdorm as pg
from pgdorm.migrate._catalog import PgNamespace
from pgdorm.testing import (
    PgContainerInfo,
    SqlCoverageRecorder,
    TemplateDatabase,
    TestDB,
    isolated_db,
    make_syrupy_extension,
    reset_tables,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    GuestReviewArchive,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    Species,
    SpeciesType,
)
from tests.test_support.fixtures import get_test_db_name, worker_db_dsn
from tests.test_support.onboarding import run_external_sql_tx
from tests.test_support.pg_catalog import PgDatabase

pytestmark = pytest.mark.integration


def _dsn_with_credentials(dsn: str, user: str, password: str) -> str:
    parts = urlsplit(dsn)
    host_port = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, f"{user}:{password}@{host_port}", parts.path, parts.query, ""))


async def test_template_database_clones_and_reset_tables_1rtt(pg_info: PgContainerInfo) -> None:
    if pg_info.pgbouncer:
        pytest.skip("TemplateDatabase database-clone test requires direct PostgreSQL connection")

    setup_calls = 0

    async def _setup(pool: pg.Pool) -> None:
        nonlocal setup_calls
        setup_calls += 1
        await pool.create_all(Region, SpeciesType, LoyaltyTierType, Guest, GuestReviewArchive)

    async with TemplateDatabase(pg_info.dsn, setup=_setup) as tpl:
        assert tpl.name is not None
        assert setup_calls == 1

        async with tpl.clone() as db1:
            await db1.insert(Region(code="EU", name="Europe"))
            await db1.insert(
                Guest(
                    email="ada@dorm.example",
                    first_name="Ada",
                    last_name="Savanna",
                    species_type_id=Species.SAVANNA,
                    loyalty_tier_type_id=LoyaltyTier.GOLD,
                ),
            )
            assert len(await db1.all(pg.select(Guest))) == 1

            async with db1.trace() as tr:
                cleared = await reset_tables(
                    db1,
                    Region,
                    SpeciesType,
                    Guest,
                    GuestReviewArchive,
                    exclude=(GuestReviewArchive,),
                )
            assert tr.rtts == 1
            rendered_trace = make_syrupy_extension()().serialize(tr)
            assert rendered_trace.startswith("Trace(rtts=1,")
            assert "guest" in cleared
            assert "region" in cleared
            assert "species_type" not in cleared
            assert "guest_review_archive" not in cleared
            assert await db1.all(pg.select(Guest)) == []
            assert await db1.all(pg.select(Region)) == []
            assert len(await db1.all(pg.select(SpeciesType))) > 0

        # Second clone starts completely clean with setup never re-run.
        async with tpl.clone() as db2:
            assert setup_calls == 1
            assert await db2.all(pg.select(Guest)) == []


async def test_isolated_db_and_teardown_connection_leak_warning(pg_info: PgContainerInfo) -> None:
    if pg_info.pgbouncer:
        pytest.skip("isolated_db test requires direct local container")

    tables = (Region, Dormitory, SpeciesType, LoyaltyTierType, Guest)
    async with isolated_db(pg_info.dsn, tables=tables) as db:
        eu = await db.insert(Region(code="EU", name="Europe"))
        await db.insert(Region(code="PT", name="Portugal", parent_region_id=eu.region_id))
        await db.insert(
            Guest(
                email="leaker@savanna.org",
                first_name="Lulu",
                last_name="Savanna",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.GOLD,
                peanut_points=10,
            )
        )
        assert len(await db.all(pg.select(Region))) == 2
        cleared = await reset_tables(db, *tables)
        assert cleared.index("guest") < cleared.index("region") or "region" in cleared
        assert await db.all(pg.select(Region)) == []
        assert await db.all(pg.select(Guest)) == []

    # Leaving a transaction checked out on exit emits ResourceWarning.
    async def _exit_with_leaked_tx() -> None:
        dangling_tx_cm = None
        try:
            async with isolated_db(pg_info.dsn, tables=(Region,)) as db:
                dangling_tx_cm = db.transaction()
                tx = await dangling_tx_cm.__aenter__()
                await tx.insert(Region(code="AF", name="Africa"))
                assert db.stats().connections_in_use == 1
        finally:
            if dangling_tx_cm is not None:
                with contextlib.suppress(RuntimeError, pg.PostgresError):
                    await dangling_tx_cm.__aexit__(RuntimeError, RuntimeError("teardown"), None)

    with pytest.warns(ResourceWarning, match=r"connection\(s\) still checked out"):
        await _exit_with_leaked_tx()

    # Empty reset_tables returns [] cleanly.
    async with isolated_db(pg_info.dsn, tables=(SpeciesType,)) as db:
        assert await reset_tables(db, SpeciesType) == []


async def test_isolated_db_connect_failure_drops_database_and_reset_tables_sql_cov(
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("isolated_db cleanup test requires direct local container")

    testing_mod = importlib.import_module("pgdorm.testing")

    async with await pg.Pool.connect(pg_info.dsn, max_size=2) as admin:
        before_dbs = {
            row[0]
            for row in await admin.all(pg.select(PgDatabase).columns(PgDatabase.datname))
            if str(row[0]).startswith("pgdorm_iso_")
        }
        with pytest.raises(TypeError, match="max_size"):
            async with isolated_db(pg_info.dsn, max_size=-1):
                pass  # pragma: no cover
        after_dbs = {
            row[0]
            for row in await admin.all(pg.select(PgDatabase).columns(PgDatabase.datname))
            if str(row[0]).startswith("pgdorm_iso_")
        }
        assert after_dbs == before_dbs

        # Schema fallback cleanup when Pool.connect fails after CREATE SCHEMA.
        bad_schema = "t_connect_fail_cleanup"
        bad_cfg = testing_mod._IsolationConfig(max_size=-1)
        with pytest.raises(TypeError, match="max_size"):
            async with testing_mod._open_isolated_schema(admin, pg_info.dsn, bad_schema, bad_cfg):
                pass  # pragma: no cover
        remaining = await admin.all(pg.select(PgNamespace).where(PgNamespace.nspname == bad_schema))
        assert remaining == []

    # Cover both non_zero_rows (populated) and zero_rows (empty) SQL branches on UPDATE + 4 DELETEs.
    cov_tables = (
        Region,
        Dormitory,
        RoomCategoryType,
        Room,
        SpeciesType,
        LoyaltyTierType,
        Guest,
    )
    async with isolated_db(pg_info.dsn, tables=cov_tables) as db:
        eu = await db.insert(Region(code="EU", name="Europe"))
        pt = await db.insert(Region(code="PT", name="Portugal", parent_region_id=eu.region_id))
        dorm = await db.insert(
            Dormitory(
                region_id=pt.region_id,
                code="LIS",
                name="Lisbon Dorm",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                city_tax=Decimal("4.00"),
                opened_on=date(2024, 5, 1),
            )
        )
        await db.insert(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_weight_kg=2_000,
                max_guests=2,
            )
        )
        await db.insert(
            Guest(
                email="sqlcov@savanna.org",
                first_name="Ada",
                last_name="Savanna",
                species_type_id=Species.SAVANNA,
                loyalty_tier_type_id=LoyaltyTier.GOLD,
                peanut_points=10,
            )
        )
        with SqlCoverageRecorder(sources=("pgdorm.testing",)) as cov:
            cleared_populated = await reset_tables(db, Region, Dormitory, Room, Guest)
            cleared_empty = await reset_tables(db, Region, Dormitory, Room, Guest)
        assert set(cleared_populated) == {"region", "dormitory", "room", "guest"}
        assert cleared_populated == cleared_empty
        assert await db.all(pg.select(Region)) == []
        assert await db.all(pg.select(Dormitory)) == []
        assert await db.all(pg.select(Room)) == []
        assert await db.all(pg.select(Guest)) == []
        report = cov.report()
        assert report.probe_error_queries == ()
        assert report.unacknowledged_unprobeable_queries == ()
        assert report.total_branches > 0
        assert report.covered_branches == report.total_branches
        assert report.missed_branches == 0


async def test_template_setup_error_keep_on_failure_and_strict_leaks(
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("TemplateDatabase lifecycle test requires direct local container")

    async def _boom(_pool: pg.Pool) -> None:
        raise ValueError("setup boom")

    async with await pg.Pool.connect(pg_info.dsn, max_size=2) as admin:
        before_dbs = {
            row[0]
            for row in await admin.all(pg.select(PgDatabase).columns(PgDatabase.datname))
            if str(row[0]).startswith("pgdorm_tpl_")
        }
        tpl_fail = TemplateDatabase(pg_info.dsn, setup=_boom)
        with pytest.raises(ValueError, match="setup boom"):
            async with tpl_fail:
                pass  # pragma: no cover
        assert tpl_fail.name is None
        after_dbs = {
            row[0]
            for row in await admin.all(pg.select(PgDatabase).columns(PgDatabase.datname))
            if str(row[0]).startswith("pgdorm_tpl_")
        }
        assert after_dbs <= before_dbs

        # keep_on_failure=True preserves the database on exception; check_leaks=False skips check.
        kept_db_name = ""

        async def _fail_with_keep() -> None:
            nonlocal kept_db_name
            async with isolated_db(
                pg_info.dsn,
                tables=(Region,),
                keep_on_failure=True,
                check_leaks=False,
            ) as db:
                kept_db_name = urlsplit(db.dsn).path.lstrip("/")
                await db.insert(Region(code="EU", name="Europe"))
                raise RuntimeError("intentional failure")

        with pytest.raises(RuntimeError, match="intentional failure"):
            await _fail_with_keep()
        try:
            existing = {
                row[0] for row in await admin.all(pg.select(PgDatabase).columns(PgDatabase.datname))
            }
            assert kept_db_name in existing
        finally:
            if kept_db_name:
                await admin.drop_database(kept_db_name, if_exists=True, force=True)

    # strict_leaks=True raises RuntimeError when a connection remains checked out at teardown.
    async with TemplateDatabase(pg_info.dsn, tables=(Region,)) as tpl:

        async def _exit_with_strict_leak() -> None:
            dangling_tx_cm = None
            try:
                async with tpl.clone(strict_leaks=True) as db:
                    dangling_tx_cm = db.transaction()
                    tx = await dangling_tx_cm.__aenter__()
                    await tx.insert(Region(code="AF", name="Africa"))
                    assert db.stats().connections_in_use == 1
            finally:
                if dangling_tx_cm is not None:
                    with contextlib.suppress(RuntimeError, pg.PostgresError):
                        await dangling_tx_cm.__aexit__(RuntimeError, RuntimeError("teardown"), None)

        with pytest.raises(RuntimeError, match=r"connection\(s\) still checked out"):
            await _exit_with_strict_leak()


async def test_restricted_role_schema_fallback_and_create_db_error(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("Role privilege fallback test requires direct local container")

    suffix = uuid4().hex[:8]
    nocreatedb_role = f"pgdorm_nocreatedb_{suffix}"
    readonly_role = f"pgdorm_readonly_{suffix}"
    role_pw = f"pw_{suffix}"
    db_name = get_test_db_name(pg_db)
    assert db_name is not None

    run_external_sql_tx(
        pg_db,
        pg_info,
        (
            f"CREATE ROLE {nocreatedb_role} LOGIN PASSWORD '{role_pw}' NOCREATEDB",
            f'GRANT CREATE ON DATABASE "{db_name}" TO {nocreatedb_role}',
            f"CREATE ROLE {readonly_role} LOGIN PASSWORD '{role_pw}' CREATEDB",
            f"ALTER ROLE {readonly_role} SET default_transaction_read_only = on",
        ),
    )
    try:
        base_dsn = worker_db_dsn(pg_info, db_name)
        nocreatedb_dsn = _dsn_with_credentials(base_dsn, nocreatedb_role, role_pw)
        readonly_dsn = _dsn_with_credentials(base_dsn, readonly_role, role_pw)

        # NOCREATEDB role triggers InsufficientPrivilegeError -> automatic schema fallback.
        async with TemplateDatabase(nocreatedb_dsn, tables=(Region,)) as tpl:
            assert tpl.name is None
            async with tpl.clone() as db:
                assert db.schema.startswith("t_")
                await db.insert(Region(code="EU", name="Europe"))
                assert len(await db.all(pg.select(Region).where(Region.code == "EU"))) == 1

        async with isolated_db(nocreatedb_dsn, tables=(Region,)) as db:
            assert db.schema.startswith("t_")
            await db.insert(Region(code="AF", name="Africa"))
            assert len(await db.all(pg.select(Region).where(Region.code == "AF"))) == 1

        # Read-only role fails CREATE DATABASE with 25006 (non-42501) -> closes admin & re-raises.
        with pytest.raises(pg.PostgresError):
            async with TemplateDatabase(readonly_dsn, tables=(Region,)):
                pass  # pragma: no cover
    finally:
        run_external_sql_tx(
            pg_db,
            pg_info,
            (
                f"DROP OWNED BY {nocreatedb_role} CASCADE",
                f'REVOKE ALL ON DATABASE "{db_name}" FROM {nocreatedb_role}',
                f"DROP ROLE IF EXISTS {nocreatedb_role}",
                f"DROP ROLE IF EXISTS {readonly_role}",
            ),
        )


async def test_reset_tables_populated_and_empty_branches(pg_db: TestDB) -> None:
    await pg_db.create_all(
        Region, Dormitory, RoomCategoryType, Room, SpeciesType, LoyaltyTierType, Guest
    )
    eu = await pg_db.insert(Region(code="EU", name="Europe"))
    pt = await pg_db.insert(Region(code="PT", name="Portugal", parent_region_id=eu.region_id))
    dorm = await pg_db.insert(
        Dormitory(
            region_id=pt.region_id,
            code="LIS",
            name="Lisbon Dorm",
            city="Lisbon",
            country="PT",
            timezone="Europe/Lisbon",
            city_tax=Decimal("4.00"),
            opened_on=date(2024, 5, 1),
        )
    )
    await pg_db.insert(
        Room(
            dormitory_id=dorm.dormitory_id,
            number="101",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=2_000,
            max_guests=2,
        )
    )
    await pg_db.insert(
        Guest(
            email="sqlcov-reset@savanna.org",
            first_name="Ada",
            last_name="Savanna",
            species_type_id=Species.SAVANNA,
            loyalty_tier_type_id=LoyaltyTier.GOLD,
            peanut_points=10,
        )
    )
    cleared_populated = await reset_tables(pg_db, Region, Dormitory, Room, Guest)
    cleared_empty = await reset_tables(pg_db, Region, Dormitory, Room, Guest)
    assert set(cleared_populated) == {"region", "dormitory", "room", "guest"}
    assert cleared_populated == cleared_empty
