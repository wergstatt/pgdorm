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
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    reset_tables,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    Species,
    SpeciesType,
)

pytestmark = pytest.mark.integration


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


@pytest.mark.pool_mode("direct")
async def test_make_db_fixtures_three_line_conftest_and_baseline_diff_live(
    pg_info: PgContainerInfo,
    tmp_path: Path,
) -> None:
    if pg_info.pgbouncer:
        pytest.skip("make_db_fixtures lifecycle test requires direct local container")

    testing_mod = importlib.import_module("pgdorm.testing")

    # 1. Exercise make_db_fixtures() closures in-process + schema-fallback + container starter.
    fixtures = testing_mod.make_db_fixtures(pgd.Registry(Region), dsn=pg_info.dsn)

    def _fixture_fn(fixture: Any) -> Any:
        return fixture._fixture_function

    pg_dsn_fn = _fixture_fn(fixtures["pg_dsn"])
    pg_tpl_fn = _fixture_fn(fixtures["pg_template"])
    db_fn = _fixture_fn(fixtures["db"])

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
                assert len(await cloned.all(pgd.select(Region))) == 1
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
        pool_mode=pgd.enums.PoolMode.DIRECT,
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
        assert len(await fallback_db.all(pgd.select(Region))) == 1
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
        "import pgdorm as pgd\n"
        "from pgdorm.testing import TestDB\n"
        "from tests.test_support.dorm import Region\n\n"
        "async def test_query_regions(db: TestDB) -> None:\n"
        "    await db.insert(Region(code='EU', name='Europe'))\n"
        "    await db.insert(Region(code='AS', name='Asia'))\n"
        "    rows = await db.all(pgd.select(Region).where(Region.code == 'EU'))\n"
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
    async with await pgd.Pool.connect(pg_info.dsn, max_size=1) as admin:
        try:
            async with await pgd.Pool.connect(kept_dsn, max_size=1) as kept_pool:
                rows = await kept_pool.all(pgd.select(Region))
                assert len(rows) == 2
        finally:
            await admin.drop_database(kept_db_name, if_exists=True, force=True)
