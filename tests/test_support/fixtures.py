"""Pytest plugin providing capability markers, auto-tiering, and 3-tier Dormitory DB fixtures."""

import inspect
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

import pgdorm as pgd
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.factories import (
    DormSeededEnv,
    create_dorm_schema,
    reset_dorm_tables,
    seed_full_dorm,
)

_TESTS_ROOT = Path(__file__).resolve().parent.parent
_VERSION_REQ_RE = re.compile(r"^(>=|==|>|<=|<)\s*(\d+)$")


def matches_pg_version(actual: int, spec: str) -> bool:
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


_matches_version = matches_pg_version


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
        elif top != "test_support":
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def _worker_tag(request: pytest.FixtureRequest) -> str:
    worker_id = str(getattr(request.config, "workerinput", {}).get("workerid", "master"))
    return f"{worker_id}_{uuid.uuid4().hex[:6]}"


_DB_NAME_BY_TEST_DB: dict[int, str] = {}


def register_test_db_name(test_db: TestDB, db_name: str) -> None:
    _DB_NAME_BY_TEST_DB[id(test_db)] = db_name


def get_test_db_name(test_db: TestDB) -> str | None:
    return _DB_NAME_BY_TEST_DB.get(id(test_db))


def unregister_test_db_name(test_db: TestDB) -> None:
    _DB_NAME_BY_TEST_DB.pop(id(test_db), None)


def replace_dsn_database(dsn: str, db_name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))


def worker_db_dsn(pg_info: PgContainerInfo, db_name: str) -> str:
    return replace_dsn_database(pg_info.dsn, db_name)


def direct_db_dsn(pg_info: PgContainerInfo, db_name: str | None = None) -> str:
    """Return a direct PostgreSQL DSN (bypassing PgBouncer when `admin_dsn` is available)."""
    base = pg_info.admin_dsn if pg_info.admin_dsn is not None else pg_info.dsn
    return replace_dsn_database(base, db_name or pg_info.database)


async def create_test_database(
    admin_pool: pgd.Pool,
    db_name: str,
    *,
    template: str | None = "pgdorm_template",
) -> None:
    """Create an isolated test DB over native PG wire (using FILE_COPY when supported)."""
    create_fn = admin_pool.create_database
    supports_strategy = "strategy" in inspect.signature(create_fn).parameters
    try:
        if template is not None and supports_strategy:
            await create_fn(db_name, template=template, strategy="file_copy")  # ty: ignore[unknown-argument]
        else:
            await create_fn(db_name, template=template)
    except pgd.PostgresError as exc:
        if template == "pgdorm_template" and exc.sqlstate == "3D000":
            await create_fn(db_name)
        else:
            raise


@pytest.fixture(scope="session")
async def admin_pool(pg_info: PgContainerInfo) -> AsyncIterator[pgd.Pool]:
    """Session-scoped wire pool on `postgres` for 1-RTT native CREATE/DROP DATABASE."""
    if pg_info.admin_dsn is not None:
        admin_dsn = pg_info.admin_dsn
        admin_mode = pgd.enums.PoolMode.DIRECT
    else:
        admin_dsn = worker_db_dsn(pg_info, "postgres")
        admin_mode = pg_info.pool_mode
    pool = await pgd.Pool.connect(
        admin_dsn,
        max_size=2,
        pool_mode=admin_mode,
    )
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture(scope="session")
async def _dorm_ro_env(
    pg_info: PgContainerInfo, admin_pool: pgd.Pool, _worker_tag: str
) -> AsyncIterator[DormSeededEnv]:
    """Worker-scoped Elephant Dormitory database created and seeded ONCE per pytest worker."""
    db_name = f"dorm_ro_{_worker_tag}"
    await create_test_database(admin_pool, db_name, template="pgdorm_template")
    pool = await pgd.Pool.connect(
        worker_db_dsn(pg_info, db_name),
        max_size=4,
        pool_mode=pg_info.pool_mode,
    )
    try:
        await create_dorm_schema(pool)
        seed = await seed_full_dorm(pool)
        yield DormSeededEnv(pool=pool.read_only(), schema=db_name, seed=seed)
    finally:
        await pool.close()
        await admin_pool.drop_database(db_name, if_exists=True, force=True)


@pytest.fixture
def dorm_seeded(_dorm_ro_env: DormSeededEnv) -> DormSeededEnv:
    """Zero-DDL, zero-seed read-only Elephant Dormitory fixture (parallel-safe across workers)."""
    return _dorm_ro_env


@pytest.fixture(scope="session")
async def _dorm_rw_pool(
    pg_info: PgContainerInfo, admin_pool: pgd.Pool, _worker_tag: str
) -> AsyncIterator[TestDB]:
    """Worker-scoped read-write Elephant Dormitory database with DDL & TypeTables built ONCE."""
    db_name = f"dorm_rw_{_worker_tag}"
    await create_test_database(admin_pool, db_name, template="pgdorm_template")
    db_dsn = worker_db_dsn(pg_info, db_name)
    pool = await pgd.Pool.connect(
        db_dsn,
        max_size=4,
        pool_mode=pg_info.pool_mode,
    )
    try:
        await create_dorm_schema(pool)
        yield TestDB(pool, db_name, dsn=db_dsn)
    finally:
        await pool.close()
        await admin_pool.drop_database(db_name, if_exists=True, force=True)


@pytest.fixture
async def dorm_db(_dorm_rw_pool: TestDB) -> TestDB:
    """Fast-reset Elephant Dormitory DB (~1-2ms 1-RTT cleanup; keeps DDL & TypeTables intact)."""
    await reset_dorm_tables(_dorm_rw_pool)
    return _dorm_rw_pool
