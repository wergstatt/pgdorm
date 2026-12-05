"""Shared helpers for brownfield scaffold-and-bind migration tests."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo


@asynccontextmanager
async def schema_pool(info: PgContainerInfo, schema: str) -> AsyncGenerator[pg.Pool]:
    pool = await pg.Pool.connect(info.dsn, search_path=schema, max_size=2)
    try:
        yield pool
    finally:
        await pool.close()


async def bind_models(pool: pg.Pool, schema: str) -> tuple[str, pgm.MigrationApp]:
    code = (await pgm.scaffold_from_db(pool, schema=schema)).code
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    app = ns["APP"]
    assert isinstance(app, pgm.MigrationApp)
    return code, app


async def residual(pool: pg.Pool, schema: str, app: pgm.MigrationApp) -> int:
    plan = await pgm.plan_migration(
        pool, app.tables, schema=schema, ignore_tables=app.ignore_tables
    )
    return len(plan.ops)
