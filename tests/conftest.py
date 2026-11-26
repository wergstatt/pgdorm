import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from filelock import FileLock
from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB, make_syrupy_extension

_PgdormSnapshotExt = make_syrupy_extension()

_BOOTSTRAP_SQL = """
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE EXTENSION IF NOT EXISTS btree_gist;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pgdorm_rls_user') THEN
        CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS;
    END IF;
END $$;
""".strip()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--pg",
        action="store",
        default="18",
        help="Comma-separated PostgreSQL major versions to test against (e.g. '18' or '18,19').",
    )
    parser.addoption(
        "--update-readmes",
        action="store_true",
        default=False,
        help="Regenerate scenario README.md + schema.svg files from live PG 18 plans.",
    )
    parser.addoption(
        "--check-readmes",
        action="store_true",
        default=False,
        help="Fail if any scenario README.md or schema.svg has drifted from live schema/plans.",
    )


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "pg_version" in metafunc.fixturenames:
        raw = str(metafunc.config.getoption("--pg"))
        versions = [int(v.strip()) for v in raw.split(",") if v.strip()]
        metafunc.parametrize(
            "pg_version", versions, scope="session", ids=[f"pg{v}" for v in versions]
        )


def _start_pg_container(pg_version: int) -> tuple[PostgresContainer, PgContainerInfo]:
    container = PostgresContainer(
        image=f"postgres:{pg_version}-alpine",
        username="postgres",
        password="pgdorm_test_password",
        dbname="pgdorm",
        driver=None,
    ).with_command(
        "postgres -c shared_preload_libraries=pg_stat_statements -c pg_stat_statements.track=all"
    )
    container.start()
    code, output = container.exec(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "pgdorm",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            _BOOTSTRAP_SQL,
        ]
    )
    if code != 0:
        container.stop()
        raise RuntimeError(f"Failed to bootstrap PG {pg_version}: {output.decode()}")

    info = PgContainerInfo(
        major_version=pg_version,
        host=container.get_container_host_ip(),
        port=int(container.get_exposed_port(5432)),
        user="postgres",
        password="pgdorm_test_password",
        database="pgdorm",
    )
    return container, info


@pytest.fixture(scope="session")
def pg_info(
    pg_version: int,
    tmp_path_factory: pytest.TempPathFactory,
    request: pytest.FixtureRequest,
) -> Iterator[PgContainerInfo]:
    """Start exactly ONE PG container per major version, even under `pytest -n auto` xdist."""
    worker_id = getattr(request.config, "workerinput", {}).get("workerid", "master")
    if worker_id == "master":
        container, info = _start_pg_container(pg_version)
        try:
            yield info
        finally:
            container.stop()
        return

    # Under pytest-xdist, coordinate via FileLock + refcount in shared parent tmp dir so
    # all workers share one single PostgreSQL container with isolated per-test schemas.
    shared_dir: Path = tmp_path_factory.getbasetemp().parent
    lock = FileLock(str(shared_dir / f"pg_{pg_version}.lock"))
    state_file = shared_dir / f"pg_{pg_version}.json"
    owner_container: PostgresContainer | None = None

    with lock:
        if state_file.is_file():
            state = json.loads(state_file.read_text())
            state["refs"] += 1
            state_file.write_text(json.dumps(state))
            info = PgContainerInfo(**state["info"])
        else:
            owner_container, info = _start_pg_container(pg_version)
            state_file.write_text(
                json.dumps(
                    {
                        "refs": 1,
                        "info": {
                            "major_version": info.major_version,
                            "host": info.host,
                            "port": info.port,
                            "user": info.user,
                            "password": info.password,
                            "database": info.database,
                        },
                    }
                )
            )

    try:
        yield info
    finally:
        with lock:
            state = json.loads(state_file.read_text())
            state["refs"] -= 1
            state_file.write_text(json.dumps(state))
            remaining = state["refs"]

        if owner_container is not None:
            # Wait briefly for sibling workers to finish before stopping the shared container
            deadline = time.monotonic() + 30.0
            while remaining > 0 and time.monotonic() < deadline:
                time.sleep(0.05)
                with lock:
                    remaining = json.loads(state_file.read_text())["refs"]
            owner_container.stop()


@pytest.fixture
async def pg_db(pg_info: PgContainerInfo) -> AsyncIterator[TestDB]:
    """Per-test `TestDB` pinned to its own isolated PostgreSQL schema (parallel-safe!)."""
    schema_name = f"t_{uuid.uuid4().hex[:12]}"
    admin = await pg.Pool.connect(pg_info.dsn, max_size=1)
    schema_id = pg.ident(schema_name)
    await admin.execute_raw(t"CREATE SCHEMA {schema_id}")
    pool = await pg.Pool.connect(pg_info.dsn, max_size=4, search_path=schema_name)
    try:
        yield TestDB(pool, schema_name)
    finally:
        await pool.close()
        await admin.execute_raw(t"DROP SCHEMA IF EXISTS {schema_id} CASCADE")
        await admin.close()


@pytest.fixture
def pg_snapshot(snapshot: Any) -> Any:
    return snapshot.use_extension(_PgdormSnapshotExt)
