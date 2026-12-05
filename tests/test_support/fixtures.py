"""Pytest plugin providing capability markers, auto-tiering, and 3-tier Dormitory DB fixtures."""

import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import docker
import pytest

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.factories import (
    DormSeededEnv,
    create_dorm_schema,
    reset_dorm_tables,
    seed_full_dorm,
)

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
        elif top != "test_support":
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


_DB_NAME_BY_TEST_DB: dict[int, str] = {}


def register_test_db_name(test_db: TestDB, db_name: str) -> None:
    _DB_NAME_BY_TEST_DB[id(test_db)] = db_name


def get_test_db_name(test_db: TestDB) -> str | None:
    return _DB_NAME_BY_TEST_DB.get(id(test_db))


def unregister_test_db_name(test_db: TestDB) -> None:
    _DB_NAME_BY_TEST_DB.pop(id(test_db), None)


def psql_exec(container_id: str, database: str, sql: str) -> None:
    client = docker.from_env()
    try:
        container = client.containers.get(container_id)
        exit_code, output = container.exec_run(
            ["psql", "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-c", sql]
        )
    finally:
        client.close()
    if exit_code != 0:
        msg = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else str(output)
        raise RuntimeError(f"psql_exec failed on {database} (exit {exit_code}): {msg}")


def worker_db_dsn(pg_info: PgContainerInfo, db_name: str) -> str:
    return f"postgresql://{pg_info.user}:{pg_info.password}@{pg_info.host}:{pg_info.port}/{db_name}"


@pytest.fixture(scope="session")
async def _dorm_ro_env(pg_info: PgContainerInfo, _worker_tag: str) -> AsyncIterator[DormSeededEnv]:
    """Worker-scoped Elephant Dormitory database created and seeded ONCE per pytest worker."""
    db_name = f"dorm_ro_{_worker_tag}"
    assert pg_info.container_id is not None, "dorm_seeded requires a Docker PG container"
    psql_exec(
        pg_info.container_id, "postgres", f'CREATE DATABASE "{db_name}" TEMPLATE pgdorm_template'
    )
    pool = await pg.Pool.connect(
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
        psql_exec(
            pg_info.container_id, "postgres", f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'
        )


@pytest.fixture
def dorm_seeded(_dorm_ro_env: DormSeededEnv) -> DormSeededEnv:
    """Zero-DDL, zero-seed read-only Elephant Dormitory fixture (parallel-safe across workers)."""
    return _dorm_ro_env


@pytest.fixture(scope="session")
async def _dorm_rw_pool(pg_info: PgContainerInfo, _worker_tag: str) -> AsyncIterator[TestDB]:
    """Worker-scoped read-write Elephant Dormitory database with DDL & TypeTables built ONCE."""
    db_name = f"dorm_rw_{_worker_tag}"
    assert pg_info.container_id is not None, "dorm_db requires a Docker PG container"
    psql_exec(
        pg_info.container_id, "postgres", f'CREATE DATABASE "{db_name}" TEMPLATE pgdorm_template'
    )
    db_dsn = worker_db_dsn(pg_info, db_name)
    pool = await pg.Pool.connect(
        db_dsn,
        max_size=4,
        pool_mode=pg_info.pool_mode,
    )
    try:
        await create_dorm_schema(pool)
        yield TestDB(pool, db_name, dsn=db_dsn)
    finally:
        await pool.close()
        psql_exec(
            pg_info.container_id, "postgres", f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'
        )


@pytest.fixture
async def dorm_db(_dorm_rw_pool: TestDB) -> TestDB:
    """Fast-reset Elephant Dormitory DB (~1-2ms 1-RTT cleanup; keeps DDL & TypeTables intact)."""
    await reset_dorm_tables(_dorm_rw_pool)
    return _dorm_rw_pool
