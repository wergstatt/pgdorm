"""Live PostgreSQL tests for `TemplateDatabase`, `isolated_db`, `reset_tables`, and leak checks."""

import asyncio
import contextlib
import importlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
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


async def test_make_db_fixtures_three_line_conftest_and_baseline_diff_live(
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("make_db_fixtures lifecycle test requires direct local container")

    testing_mod = importlib.import_module("pgdorm.testing")

    # 1. Exercise make_db_fixtures() closures in-process + schema-fallback + container starter.
    fixtures = testing_mod.make_db_fixtures(tables=(Region,), dsn=pg_info.dsn)
    pg_dsn_fn = getattr(fixtures["pg_dsn"], "_fixture_function")  # noqa: B009
    pg_tpl_fn = getattr(fixtures["pg_template"], "_fixture_function")  # noqa: B009
    db_fn = getattr(fixtures["db"], "_fixture_function")  # noqa: B009

    class _FakeFactory:
        def getbasetemp(self) -> Path:
            return tmp_path / "basetemp"

    class _FakeReq:
        def __init__(self, *, cli_dsn: str | None = None) -> None:
            self.config = type(
                "_Cfg",
                (),
                {
                    "getoption": lambda _s, name: cli_dsn if name == "--pgdorm-dsn" else False,
                    "workerinput": {"workerid": "master"},
                },
            )()
            self.node = type("_Node", (), {})()

    dsn_gen = pg_dsn_fn(_FakeFactory(), _FakeReq(cli_dsn=pg_info.dsn))
    active_dsn = next(dsn_gen)
    assert active_dsn == pg_info.dsn
    try:

        def _enter_tpl() -> tuple[Iterator[object], object]:
            gen: Iterator[object] = pg_tpl_fn(active_dsn)
            return gen, next(gen)

        def _exit_tpl(gen: Iterator[object]) -> None:
            with contextlib.suppress(StopIteration):
                next(gen)

        tpl_gen, spec = await asyncio.to_thread(_enter_tpl)
        try:
            assert getattr(spec, "template_name", None) is not None
            db_agen = db_fn(spec, _FakeReq())
            cloned = await db_agen.__anext__()
            try:
                await cloned.insert(Region(code="EU", name="Europe"))
                assert len(await cloned.all(pg.select(Region))) == 1
            finally:
                with contextlib.suppress(StopIteration, StopAsyncIteration):
                    await db_agen.__anext__()
        finally:
            await asyncio.to_thread(_exit_tpl, tpl_gen)
    finally:
        with contextlib.suppress(StopIteration):
            next(dsn_gen)

    # Also verify fallback branch (can_create_db=False) and _start_postgres_container lifecycle.
    fallback_spec = testing_mod._TemplateSpec(
        dsn=pg_info.dsn,
        tables=(Region,),
        setup=None,
        pool_mode=pg.enums.PoolMode.DIRECT,
        template_name=None,
        can_create_db=False,
    )
    async with testing_mod._clone_template_spec(
        fallback_spec,
        max_size=2,
        keep_on_failure=False,
        strict_leaks=False,
        is_failed=lambda: False,
    ) as fallback_db:
        await fallback_db.insert(Region(code="AF", name="Africa"))
        assert len(await fallback_db.all(pg.select(Region))) == 1
    await testing_mod._drop_template_spec(fallback_spec)

    started_url, stop_started = await asyncio.to_thread(
        testing_mod._start_postgres_container, testing_mod.PG18_IMAGE, None
    )
    try:
        assert started_url.startswith("postgresql://")
    finally:
        await asyncio.to_thread(stop_started)

    # 2. End-to-end 3-line conftest.py with --pgdorm-dsn, --pgdorm-keep-db-on-failure,
    #    and --pgdorm-sql-cov-baseline / --pgdorm-sql-cov-fail-on-regression!
    app_dir = tmp_path / "mini_app"
    app_dir.mkdir()
    (app_dir / "conftest.py").write_text(
        "from pgdorm.testing import make_db_fixtures\n"
        "from tests.test_support.dorm import Region\n"
        "globals().update(make_db_fixtures(tables=(Region,)))\n",
        encoding="utf-8",
    )
    (app_dir / "test_regions.py").write_text(
        "import os\n"
        "import pgdorm as pg\n"
        "from pgdorm.testing import TestDB\n"
        "from tests.test_support.dorm import Region\n\n"
        "async def test_query_regions(db: TestDB) -> None:\n"
        "    await db.insert(Region(code='EU', name='Europe'))\n"
        "    await db.insert(Region(code='AS', name='Asia'))\n"
        "    rows = await db.all(pg.select(Region).where(Region.code == 'EU'))\n"
        "    assert [r.code for r in rows] == ['EU']\n"
        "    if os.environ.get('FAIL_KEEP_DB') == '1':\n"
        "        (db_marker := os.environ['KEEP_MARKER_FILE'])\n"
        "        open(db_marker, 'w', encoding='utf-8').write(db.dsn)\n"
        "        assert False, 'intentional failure to test --pgdorm-keep-db-on-failure'\n",
        encoding="utf-8",
    )
    baseline_json = tmp_path / "baseline.json"
    env = {
        **dict(os.environ),
        "PYTHONPATH": f"{Path.cwd()}:{Path.cwd() / 'examples'}",
    }

    def _run_pytest(
        args: list[str], extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(app_dir),
                "-p",
                "no:cacheprovider",
                "-o",
                "asyncio_mode=auto",
                "-o",
                "addopts=",
                *args,
            ],
            env={**env, **(extra_env or {})},
            capture_output=True,
            text=True,
            check=False,
        )

    res_base = await asyncio.to_thread(
        _run_pytest,
        [
            f"--pgdorm-dsn={pg_info.dsn}",
            "--pgdorm-sql-cov",
            f"--pgdorm-sql-cov-report=json:{baseline_json}",
        ],
    )
    assert res_base.returncode == 0, res_base.stdout + res_base.stderr
    assert baseline_json.is_file()
    base_data = json.loads(baseline_json.read_text(encoding="utf-8"))
    assert base_data["summary"]["covered_branches"] > 0

    # Re-run against baseline with --pgdorm-sql-cov-fail-on-regression -> passes with diff output.
    res_same = await asyncio.to_thread(
        _run_pytest,
        [
            f"--pgdorm-dsn={pg_info.dsn}",
            f"--pgdorm-sql-cov-baseline={baseline_json}",
            "--pgdorm-sql-cov-fail-on-regression",
        ],
    )
    assert res_same.returncode == 0, res_same.stdout + res_same.stderr
    assert "SQL Coverage Diff:" in res_same.stdout

    # Run failing test with --pgdorm-keep-db-on-failure -> DB survives teardown (then clean it up).
    marker_file = tmp_path / "kept_dsn.txt"
    res_keep = await asyncio.to_thread(
        _run_pytest,
        [f"--pgdorm-dsn={pg_info.dsn}", "--pgdorm-keep-db-on-failure"],
        {"FAIL_KEEP_DB": "1", "KEEP_MARKER_FILE": str(marker_file)},
    )
    assert res_keep.returncode == 1
    kept_dsn = marker_file.read_text(encoding="utf-8").strip()
    kept_db_name = kept_dsn.rsplit("/", 1)[-1]
    async with await pg.Pool.connect(pg_info.dsn, max_size=1) as admin:
        try:
            async with await pg.Pool.connect(kept_dsn, max_size=1) as kept_pool:
                rows = await kept_pool.all(pg.select(Region))
                assert len(rows) == 2
        finally:
            await admin.drop_database(kept_db_name, if_exists=True, force=True)
