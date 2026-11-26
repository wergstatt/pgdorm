"""Smoke tests verifying the PyO3 Rust extension and PostgreSQL 18+ test container."""

from __future__ import annotations

from testcontainers.community.postgres import PostgresContainer

import pgdorm as pg
from pgdorm.testing import PgContainerInfo


def test_pyo3_extension_loaded() -> None:
    assert pg.engine_version() == "0.1.0"
    assert pg.min_postgres_version() == 180_000


def test_postgres_container_ready(
    pg_container: tuple[PostgresContainer, PgContainerInfo],
    pg_schema: str,
) -> None:
    container, info = pg_container
    code, out = container.exec(
        [
            "psql",
            "-U",
            info.user,
            "-d",
            info.database,
            "-tAc",
            "SELECT current_setting('server_version_num')::int;",
        ]
    )
    assert code == 0
    version_num = int(out.decode().strip())
    assert version_num >= pg.min_postgres_version()
    assert pg_schema.startswith("t_")
