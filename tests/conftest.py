"""Pytest harness: session-scoped PostgreSQL 18/19 container(s), isolated schemas, & README sync."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm.testing import PgContainerInfo, TestDB, make_syrupy_extension

_PgdormSnapshotExt = make_syrupy_extension()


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
        help="Regenerate scenario README.md files with Mermaid ERDs and PG 18 plans.",
    )
    parser.addoption(
        "--check-readmes",
        action="store_true",
        default=False,
        help="Fail if any scenario README.md has drifted from live schema/plans.",
    )


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "pg_version" in metafunc.fixturenames:
        raw = str(metafunc.config.getoption("--pg"))
        versions = [int(v.strip()) for v in raw.split(",") if v.strip()]
        metafunc.parametrize(
            "pg_version", versions, scope="session", ids=[f"pg{v}" for v in versions]
        )


@pytest.fixture(scope="session")
def pg_container(pg_version: int) -> Iterator[tuple[PostgresContainer, PgContainerInfo]]:
    image = f"postgres:{pg_version}-alpine"
    container = PostgresContainer(
        image=image,
        username="postgres",
        password="pgdorm_test_password",
        dbname="pgdorm",
        driver=None,
    ).with_command(
        "postgres -c shared_preload_libraries=pg_stat_statements -c pg_stat_statements.track=all"
    )
    with container as started:
        code, output = started.exec(
            [
                "psql",
                "-U",
                "postgres",
                "-d",
                "pgdorm",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "CREATE EXTENSION IF NOT EXISTS pg_stat_statements; "
                "CREATE EXTENSION IF NOT EXISTS btree_gist;",
            ]
        )
        assert code == 0, f"Failed to enable pg_stat_statements: {output.decode()}"

        info = PgContainerInfo(
            major_version=pg_version,
            host=started.get_container_host_ip(),
            port=int(started.get_exposed_port(5432)),
            user="postgres",
            password="pgdorm_test_password",
            database="pgdorm",
        )
        yield started, info


@pytest.fixture
def pg_schema(pg_container: tuple[PostgresContainer, PgContainerInfo]) -> Iterator[str]:
    """Isolated per-test PostgreSQL schema created and dropped cleanly around each test."""
    container, _ = pg_container
    schema_name = f"t_{uuid.uuid4().hex[:12]}"
    code, out = container.exec(
        [
            "psql",
            "-U",
            "postgres",
            "-d",
            "pgdorm",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f'CREATE SCHEMA "{schema_name}";',
        ]
    )
    assert code == 0, f"Failed to create schema: {out.decode()}"
    try:
        yield schema_name
    finally:
        container.exec(
            [
                "psql",
                "-U",
                "postgres",
                "-d",
                "pgdorm",
                "-c",
                f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE;',
            ]
        )


@pytest.fixture
async def pg_db(
    pg_container: tuple[PostgresContainer, PgContainerInfo],
    pg_schema: str,
) -> AsyncIterator[TestDB]:
    """Per-test `TestDB` pool backed by Rust `pgdorm-wire` pinned to an isolated schema."""
    _, info = pg_container
    pool = await pg.Pool.connect(info.dsn, max_size=4, search_path=pg_schema)
    yield TestDB(pool, pg_schema)


@pytest.fixture
def pg_snapshot(snapshot: Any) -> Any:
    """Syrupy snapshot fixture with typed `pgdorm` model/trace printing & PG18/19 shared keys."""
    return snapshot.use_extension(_PgdormSnapshotExt)
