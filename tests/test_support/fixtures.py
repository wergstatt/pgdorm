"""Pytest plugin providing capability markers, auto-tiering, and 3-tier Dormitory DB fixtures."""

import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import DORM_CORE_TABLES
from tests.test_support.factories import DormSeededEnv, reset_dorm_tables, seed_full_dorm

_TESTS_ROOT = Path(__file__).resolve().parent.parent
_VERSION_REQ_RE = re.compile(r"^(>=|==|>|<=|<)\s*(\d+)$")


def _matches_version(actual: int, spec: str) -> bool:
    m = _VERSION_REQ_RE.match(spec.strip())
    if m is None:
        raise ValueError(f"Unsupported @pytest.mark.pg specifier: {spec!r} (expected e.g. '>=19')")
    op, target_str = m.groups()
    target = int(target_str)
    if op == ">=":
        return actual >= target
    if op == "==":
        return actual == target
    if op == ">":
        return actual > target
    if op == "<=":
        return actual <= target
    return actual < target


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Auto-apply tier markers (`unit`, `integration`, `docs`, `typing`, `architecture`)."""
    for item in items:
        try:
            rel = Path(str(item.path)).resolve().relative_to(_TESTS_ROOT)
        except ValueError:
            continue
        top = rel.parts[0] if rel.parts else ""
        if top == "unit":
            item.add_marker(pytest.mark.unit)
        elif top == "docs":
            item.add_marker(pytest.mark.docs)
        elif top == "typing":
            item.add_marker(pytest.mark.typing)
        elif top == "architecture":
            item.add_marker(pytest.mark.architecture)
        elif top not in ("test_support",):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True)
def _enforce_capability_markers(request: pytest.FixtureRequest) -> None:
    """Skip tests cleanly when `@pytest.mark.pg` or `@pytest.mark.pool_mode` is unmet."""
    pg_mark = request.node.get_closest_marker("pg")
    pool_mark = request.node.get_closest_marker("pool_mode")
    if pg_mark is None and pool_mark is None:
        return

    if pg_mark is not None:
        spec = str(pg_mark.args[0])
        raw_pg = str(request.config.getoption("--pg"))
        pg_ver = (
            int(request.getfixturevalue("pg_version"))
            if "pg_version" in request.fixturenames
            else int(raw_pg.split(",")[0].strip())
        )
        if not _matches_version(pg_ver, spec):
            pytest.skip(f"requires PostgreSQL {spec} (running PG {pg_ver})")

    if pool_mark is not None:
        required_mode = str(pool_mark.args[0])
        use_pgbouncer = bool(request.config.getoption("--pgbouncer"))
        actual_mode = "transaction" if use_pgbouncer else "direct"
        if actual_mode != required_mode:
            pytest.skip(f"requires pool_mode={required_mode!r} (running {actual_mode!r})")


@pytest.fixture(scope="session")
def _worker_tag(request: pytest.FixtureRequest) -> str:
    worker_id = str(getattr(request.config, "workerinput", {}).get("workerid", "master"))
    return f"{worker_id}_{uuid.uuid4().hex[:6]}"


@pytest.fixture(scope="session")
async def _dorm_ro_env(pg_info: PgContainerInfo, _worker_tag: str) -> AsyncIterator[DormSeededEnv]:
    """Worker-scoped Elephant Dormitory schema created and seeded ONCE per pytest worker."""
    schema_name = f"dorm_ro_{_worker_tag}"
    admin = await pg.Pool.connect(pg_info.dsn, max_size=1, pool_mode=pg_info.pool_mode)
    await admin.create_schema(schema_name, if_not_exists=False)
    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=4,
        search_path=schema_name,
        pool_mode=pg_info.pool_mode,
    )
    try:
        await pool.create_all(*DORM_CORE_TABLES)
        seed = await seed_full_dorm(pool)
        yield DormSeededEnv(pool=pool.read_only(), schema=schema_name, seed=seed)
    finally:
        await pool.close()
        await admin.drop_schema(schema_name, if_exists=True, cascade=True)
        await admin.close()


@pytest.fixture
def dorm_seeded(_dorm_ro_env: DormSeededEnv) -> DormSeededEnv:
    """Zero-DDL, zero-seed read-only Elephant Dormitory fixture (parallel-safe across workers)."""
    return _dorm_ro_env


@pytest.fixture(scope="session")
async def _dorm_rw_pool(pg_info: PgContainerInfo, _worker_tag: str) -> AsyncIterator[TestDB]:
    """Worker-scoped read-write Elephant Dormitory schema with DDL & TypeTables built ONCE."""
    schema_name = f"dorm_rw_{_worker_tag}"
    admin = await pg.Pool.connect(pg_info.dsn, max_size=1, pool_mode=pg_info.pool_mode)
    await admin.create_schema(schema_name, if_not_exists=False)
    pool = await pg.Pool.connect(
        pg_info.dsn,
        max_size=4,
        search_path=schema_name,
        pool_mode=pg_info.pool_mode,
    )
    try:
        await pool.create_all(*DORM_CORE_TABLES)
        yield TestDB(pool, schema_name)
    finally:
        await pool.close()
        await admin.drop_schema(schema_name, if_exists=True, cascade=True)
        await admin.close()


@pytest.fixture
async def dorm_db(_dorm_rw_pool: TestDB) -> AsyncIterator[TestDB]:
    """Fast-reset Elephant Dormitory DB (~1-2ms 1-RTT cleanup; keeps DDL & TypeTables intact)."""
    await reset_dorm_tables(_dorm_rw_pool)
    yield _dorm_rw_pool
